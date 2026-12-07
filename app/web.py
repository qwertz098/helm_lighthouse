"""The little of a web framework the routers need, on plain Starlette.

A route function declares what it wants as parameters, and gets it filled in:

    @router.post("/{issue_id}/save")
    async def save(request: Request, issue_id: str, page: int = 1,
                   title: str = Form(""), file: UploadFile | None = File(None)): ...

- `request: Request`      the request
- a name in the path      that part of the path
- `= Form(default)`       a form field (`list[str]`: all fields of that name)
- `= File(default)`       an uploaded file
- anything else           a query parameter
- `Form(...)` / `File(...)` / no default: required, otherwise 422.

int, float and bool are converted. A function may return a Response, or a dict /
list (sent as JSON), or nothing.

This replaces FastAPI and pydantic, which cost about 11 MB of RAM for exactly this.
"""
import inspect
import re
import types
import typing

from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

__all__ = ["File", "Form", "HTTPException", "Request", "Router", "UploadFile", "error_response"]

_REQUIRED = ...


class Form:
    """Marks a parameter as a form field."""

    def __init__(self, default=_REQUIRED):
        self.default = default


class File(Form):
    """Marks a parameter as an uploaded file."""


def _convert(value: str, to):
    if to is bool:
        return value.lower() in ("1", "true", "yes", "on")
    if to in (int, float):
        return to(value)
    return value


def _plain_type(annotation):
    """int for `int`, `int | None`, `Optional[int]`; (list, str) for `list[str]`."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        annotation = args[0] if args else str
    if typing.get_origin(annotation) is list:
        return list, (typing.get_args(annotation) or (str,))[0]
    return annotation, None


def _adapt(fn, path: str, status_code: int):
    """The Starlette endpoint for a route function: one plan made here, once, of
    where each parameter comes from."""
    plan = []          # (name, source, type, item type, default)
    for name, p in inspect.signature(fn).parameters.items():
        kind, item = _plain_type(p.annotation)
        if kind is Request:
            plan.append((name, "request", None, None, None))
        elif re.search(r"\{" + name + r"(:\w+)?\}", path):      # {name} or {name:path}
            plan.append((name, "path", kind, None, _REQUIRED))
        elif isinstance(p.default, Form):
            source = "file" if isinstance(p.default, File) else "form"
            plan.append((name, source, kind, item, p.default.default))
        else:
            plan.append((name, "query", kind, item, _REQUIRED if p.default is inspect.Parameter.empty else p.default))
    needs_form = any(source in ("form", "file") for _, source, *_ in plan)

    async def endpoint(request: Request):
        form = await request.form() if needs_form else None
        kwargs = {}
        for name, source, kind, item, default in plan:
            if source == "request":
                kwargs[name] = request
                continue
            if source == "path":
                value = request.path_params.get(name)
            elif kind is list:
                values = (form if source == "form" else request.query_params).getlist(name)
                value = [v for v in values if isinstance(v, str)] or None
            elif source == "file":
                value = form.get(name)
                if not isinstance(value, UploadFile):
                    value = None
            else:
                value = (form if source == "form" else request.query_params).get(name)
                # a form field left empty counts as not sent: its default applies
                if not isinstance(value, str) or (source == "form" and value == ""):
                    value = None
            if value is None:
                if default is _REQUIRED:
                    raise HTTPException(422, f"Missing: {name}")
                value = [] if kind is list and default is None else default
            elif isinstance(value, str) or kind is list:
                try:
                    value = [_convert(v, item) for v in value] if kind is list else _convert(value, kind)
                except ValueError:
                    raise HTTPException(422, f"Not a valid value for {name}")
            kwargs[name] = value
        result = await fn(**kwargs)
        if isinstance(result, Response):
            return result
        if result is None:
            return Response(status_code=status_code)
        return JSONResponse(result, status_code=status_code)

    return endpoint


class Router:
    """Collects routes under a prefix; `routes` goes into the Starlette app."""

    def __init__(self, prefix: str = ""):
        self.prefix = prefix
        self.routes: list[Route] = []

    def _add(self, method: str, path: str, status_code: int):
        def register(fn):
            full = self.prefix + path
            self.routes.append(Route(full, _adapt(fn, full, status_code), methods=[method], name=fn.__name__))
            return fn
        return register

    # response_class is accepted and ignored: the functions return their responses
    def get(self, path: str, status_code: int = 200, response_class=None):
        return self._add("GET", path, status_code)

    def post(self, path: str, status_code: int = 200, response_class=None):
        return self._add("POST", path, status_code)

    def put(self, path: str, status_code: int = 200, response_class=None):
        return self._add("PUT", path, status_code)

    def delete(self, path: str, status_code: int = 200, response_class=None):
        return self._add("DELETE", path, status_code)


async def error_response(request: Request, exc: HTTPException) -> Response:
    """Errors as {"detail": …}: the pages show that text in a toast (static/app.js)."""
    if exc.status_code in (204, 304):
        return Response(status_code=exc.status_code, headers=exc.headers)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
