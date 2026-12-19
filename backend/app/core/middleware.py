import uuid
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


class RequestIDMiddleware(BaseHTTPMiddleware):
    """
    Attaches a unique request ID to every request/response.

    - Reads `X-Request-ID` from the incoming request (useful when a reverse
      proxy already stamps an ID).
    - Generates a new UUID if none is provided.
    - Echoes the ID back in the response header so clients can correlate logs.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = req_id

        response: Response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response
