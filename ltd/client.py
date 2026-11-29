"""Authenticated transport shared by contributor commands."""

import requests


class CoordinatorError(ValueError):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(f"HTTP {status} · {detail}")


class Client:
    def __init__(self, url, token=None):
        self.url = url.rstrip("/")
        self.token = token

    def at(self, method, path, body=None, params=None, headers=None, timeout=(8, 90)):
        request_headers = {"Authorization": "Bearer " + self.token} if self.token else {}
        if headers:
            request_headers.update(headers)
        response = requests.request(method, self.url + "/api/v1" + path, headers=request_headers, json=body,
                                    params=params, timeout=timeout, allow_redirects=False)
        try:
            result = response.json()
        except ValueError:
            raise CoordinatorError(response.status_code, "Coordinator returned an unreadable response") from None
        if not 200 <= response.status_code < 300:
            detail = result.get("detail", "Request failed") if isinstance(result, dict) else "Unexpected response shape"
            raise CoordinatorError(response.status_code, detail)
        return result
