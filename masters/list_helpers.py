"""
Shared helpers and mixins for all Master Management List/Update/Create views:
- Safe `next` / return URL preservation across Edit, Save, Enable, Disable, Delete, and Toggle
- Complete filter querystring preservation across pagination
- Configurable `per_page` selector (10 / 20 / 50 / 100)
- Graceful out-of-range page clamping (prevents 404 when deleting/disabling the last item on page N)
"""

from urllib.parse import urlsplit

from django.core.paginator import EmptyPage, InvalidPage, PageNotAnInteger
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme


_NON_LIST_FRAGMENTS = (
    "/update/",
    "/add/",
    "/delete/",
    "/enable/",
    "/disable/",
    "/toggle-",
    "/assign-slots/",
    "/export-excel/",
)


def _sanitize_master_url(request, raw_url, require_list_path=True):
    """
    Validate `raw_url` is a safe local `/Masters/...` URL and return its relative path + query.
    Returns `""` if invalid or unsafe.
    """
    if not raw_url:
        return ""
    candidate = str(raw_url).strip()
    if not candidate:
        return ""
    if not url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return ""

    parts = urlsplit(candidate)
    path = parts.path or ""
    low_path = path.lower()
    if not low_path.startswith("/masters/"):
        return ""

    if require_list_path:
        if any(frag in low_path for frag in _NON_LIST_FRAGMENTS):
            return ""

    return f"{path}?{parts.query}" if parts.query else path


def get_safe_master_return_url(request, fallback_url_name=None, allow_referer=True):
    """
    Resolve a safe `/Masters/...` return URL from POST `next`, GET `next`, or `HTTP_REFERER`.
    Falls back to `reverse(fallback_url_name)` when provided, else `""`.
    """
    candidates = [
        request.POST.get("next", ""),
        request.GET.get("next", ""),
    ]
    if allow_referer:
        candidates.append(request.META.get("HTTP_REFERER", ""))

    for raw in candidates:
        safe = _sanitize_master_url(request, raw, require_list_path=True)
        if safe:
            return safe

    if fallback_url_name:
        return reverse(fallback_url_name)
    return ""


def redirect_back_to_master(request, fallback_url_name):
    """Redirect back to the originating filtered/paginated master list page, or fallback."""
    return redirect(get_safe_master_return_url(request, fallback_url_name, allow_referer=True))


class MasterListQueryMixin:
    """
    Mixin for Master ListViews:
    - Exposes `filter_querystring` (all active GET params except `page`) for pagination links
    - Exposes `current_list_url` for Edit/Enable/Disable/Delete `next` links
    - Supports `per_page` (10, 20, 50, 100) and `sort_filter`
    - Clamps out-of-range page numbers to the last valid page instead of raising 404
    """

    PER_PAGE_CHOICES = (10, 20, 50, 100)

    def get_paginate_by(self, queryset):
        raw = (self.request.GET.get("per_page") or "").strip()
        if raw.isdigit():
            val = int(raw)
            if val in self.PER_PAGE_CHOICES:
                return val
        return getattr(self, "paginate_by", 20) or 20

    def paginate_queryset(self, queryset, page_size):
        paginator = self.get_paginator(
            queryset,
            page_size,
            orphans=self.get_paginate_orphans(),
            allow_empty_first_page=self.get_allow_empty(),
        )
        page_kwarg = self.page_kwarg
        page = self.kwargs.get(page_kwarg) or self.request.GET.get(page_kwarg) or 1
        try:
            page_number = int(page)
        except (TypeError, ValueError):
            page_number = paginator.num_pages if page == "last" else 1

        if page_number < 1:
            page_number = 1

        try:
            page_obj = paginator.page(page_number)
        except (EmptyPage, PageNotAnInteger, InvalidPage):
            page_obj = paginator.page(paginator.num_pages)

        return (paginator, page_obj, page_obj.object_list, page_obj.has_other_pages())

    def apply_sort(self, queryset, sort_map, default_order):
        sort_key = (self.request.GET.get("sort") or "").strip()
        order_fields = sort_map.get(sort_key, default_order)
        if isinstance(order_fields, str):
            order_fields = (order_fields,)
        return queryset.order_by(*order_fields)

    def get_filter_querystring(self):
        qd = self.request.GET.copy()
        qd.pop("page", None)
        # Drop empty parameters for cleaner pagination URLs
        for key in list(qd.keys()):
            values = [v for v in qd.getlist(key) if str(v).strip() != ""]
            if values:
                qd.setlist(key, values)
            else:
                qd.pop(key, None)
        return qd.urlencode()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["filter_querystring"] = self.get_filter_querystring()
        context["current_list_url"] = self.request.get_full_path()
        context["per_page"] = self.get_paginate_by(None)
        context["per_page_choices"] = self.PER_PAGE_CHOICES
        context["sort_filter"] = (self.request.GET.get("sort") or "").strip()
        return context


class MasterReturnUrlMixin:
    """
    Mixin for Master UpdateView / CreateView classes so saving or cancelling
    returns the user to the exact filtered & paginated list URL they came from.
    """

    def get_next_url(self):
        return get_safe_master_return_url(self.request, fallback_url_name=None, allow_referer=True)

    def get_success_url(self):
        next_url = self.get_next_url()
        if next_url:
            return next_url
        return super().get_success_url()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        next_url = self.get_next_url()
        context["next_url"] = next_url
        context["return_url"] = next_url or str(self.success_url)
        return context
