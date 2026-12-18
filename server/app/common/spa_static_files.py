from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.responses import Response

# A Vite build ide írja a hashelt nevű asseteket: ha a tartalmuk változik, a nevük is,
# ezért tartósan cache-elhetők.
_ASSETS_PREFIX = "assets/"
_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
_NO_CACHE = "no-cache"


class SPAStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exception:
            if exception.status_code == 404:
                filename = path.split("/")[-1]
                if "." not in filename:
                    return self._with_cache_control(
                        _NO_CACHE, await super().get_response("index.html", scope)
                    )
            raise exception

        # A StaticFiles path-ja OS-szerű elválasztóval jön, ezért normalizálunk.
        is_asset = path.replace("\\", "/").startswith(_ASSETS_PREFIX)
        return self._with_cache_control(
            _IMMUTABLE_CACHE_CONTROL if is_asset else _NO_CACHE, response
        )

    @staticmethod
    def _with_cache_control(cache_control: str, response: Response) -> Response:
        response.headers["Cache-Control"] = cache_control
        return response
