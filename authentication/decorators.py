from functools import wraps
from django.shortcuts import redirect
from django.contrib import messages
from django.http import HttpResponseForbidden, JsonResponse


def _is_ajax_or_api_request(request):
    accept = request.headers.get('Accept', '')
    xrw = request.headers.get('X-Requested-With', '')
    return (
        'application/json' in accept
        or xrw == 'XMLHttpRequest'
        or '/api/' in (request.path or '')
    )


def _has_configured_rbac_for_user_and_modules(user, accepted_modules):
    """
    Return True when RBAC records exist for both the user's role and at least one
    of `accepted_modules`, meaning Role Management is authoritative for this check.
    """
    from django.db.models import Q
    from authentication.models import Module, Role

    mod_q = Q()
    for mod in accepted_modules:
        if mod:
            mod_q |= Q(name__iexact=mod)
    if not mod_q or not Module.objects.filter(mod_q, is_active=True).exists():
        return False

    if getattr(user, 'custom_role_id', None):
        return Role.objects.filter(id=user.custom_role_id, is_active=True).exists()

    return Role.objects.filter(name=getattr(user, 'role', ''), is_active=True).exists()


def module_access_required(module_name, fallback_roles=None):
    """
    Decorator to check if user has access to a specific module (or any module
    in an iterable of accepted module names).
    Super admin always has access to all modules.

    When `fallback_roles` is provided, users whose `role` is in `fallback_roles`
    are allowed ONLY when RBAC `Role`/`Module` records are not yet configured in
    the database (e.g. unseeded environments or `--no-migrations` tests). Whenever
    the user's Role and the Module exist in DB, Role Management is authoritative.
    """
    accepted_modules = (
        tuple(module_name)
        if isinstance(module_name, (list, tuple, set))
        else (module_name,)
    )
    display_label = accepted_modules[0] if accepted_modules else 'this module'

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if _is_ajax_or_api_request(request):
                    return JsonResponse({'error': 'Authentication required'}, status=401)
                return redirect('authentication:login')

            # Super admin always has access
            if request.user.role == 'super_admin':
                return view_func(request, *args, **kwargs)

            has_access = any(
                request.user.has_module_access(mod) for mod in accepted_modules if mod
            )
            if not has_access and fallback_roles and request.user.role in fallback_roles:
                if not _has_configured_rbac_for_user_and_modules(request.user, accepted_modules):
                    has_access = True

            if not has_access:
                if _is_ajax_or_api_request(request):
                    return JsonResponse(
                        {
                            'error': 'Access denied',
                            'message': f'You do not have permission to access {display_label}.',
                        },
                        status=403,
                    )
                messages.error(request, f'You do not have permission to access {display_label}.')
                return HttpResponseForbidden("Access Denied: You do not have permission to access this module.")

            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator

def super_admin_required(view_func):
    """
    Decorator to check if user is super admin
    """
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('authentication:login')
        
        if request.user.role != 'super_admin':
            messages.error(request, 'You must be a super admin to access this page.')
            return HttpResponseForbidden("Access Denied: Super admin privileges required.")
        
        return view_func(request, *args, **kwargs)
    return wrapper

def admin_required(view_func):
    """
    Decorator to check if user is admin or super admin
    """
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('authentication:login')
        
        if request.user.role not in ['admin', 'super_admin']:
            messages.error(request, 'You must be an admin to access this page.')
            return HttpResponseForbidden("Access Denied: Admin privileges required.")
        
        return view_func(request, *args, **kwargs)
    return wrapper

def role_required(allowed_roles, module_name=None):
    """
    Decorator to check if user has one of the allowed roles (or explicit module access
    when `module_name` is provided).
    Usage: @role_required(['doctor', 'admin'])
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('authentication:login')
            
            if request.user.role in allowed_roles or request.user.role == 'super_admin':
                return view_func(request, *args, **kwargs)
            
            if module_name and hasattr(request.user, 'has_module_access') and request.user.has_module_access(module_name):
                return view_func(request, *args, **kwargs)
            
            messages.error(request, f'Access denied. This page is only for: {", ".join(allowed_roles)}.')
            return redirect('patient:home')
        return wrapper
    return decorator


