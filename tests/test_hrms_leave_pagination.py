from unittest.mock import Mock, patch

import api


def test_fetch_leaves_for_date_paginates_all_pages():
    page_1 = [{"name": f"LA-{i}", "employee": str(i)} for i in range(200)]
    page_2 = [{"name": "LA-199", "employee": "199"}, {"name": "LA-200", "employee": "200"}]

    resp_1 = Mock()
    resp_1.raise_for_status.return_value = None
    resp_1.json.return_value = {"data": page_1}

    resp_2 = Mock()
    resp_2.raise_for_status.return_value = None
    resp_2.json.return_value = {"data": page_2}

    with patch("api.requests.get", side_effect=[resp_1, resp_2]) as mock_get:
        rows = api.fetch_leaves_for_date("2026-12-28", test_token="tok")

    assert len(rows) == 201
    assert rows[-1]["name"] == "LA-200"
    assert mock_get.call_count == 2
    assert mock_get.call_args_list[0].kwargs["params"]["limit_start"] == 0
    assert mock_get.call_args_list[0].kwargs["params"]["limit_page_length"] == 200
    assert mock_get.call_args_list[1].kwargs["params"]["limit_start"] == 200
    assert mock_get.call_args_list[1].kwargs["params"]["limit_page_length"] == 200
