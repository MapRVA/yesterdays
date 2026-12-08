from django.http import HttpResponseRedirect
from django.utils.encoding import escape_uri_path
from django.utils.http import escape_leading_slashes

from subjects.sparql_safety import looks_like_qid

from .context_processors import REGION_COOKIE_MAX_AGE, REGION_COOKIE_NAME
from .models import Region

# Query parameter a link uses to pick the visitor's region, e.g.
# ``/?region=Q43421``. Only QIDs are accepted; slugs are deliberately not
# part of this contract yet.
REGION_QUERY_PARAM = "region"

# Not pages, and ``region`` can mean something else there: the image point
# tiles filter by it, and admin add forms prefill fields from the query.
EXEMPT_PATH_PREFIXES = ("/api/", "/admin/")


class SelectRegionMiddleware:
    """Let a link to any page pick the visitor's region with ``?region=<QID>``.

    The request is answered with a redirect to the same URL without the
    parameter, which saves the region in the navbar selector's cookie. Left
    in the address bar, the parameter would undo the visitor's next choice
    in the selector, which reloads the page. Unknown or malformed values are
    dropped without touching the cookie, so a stale link still works.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if (
            request.method not in ("GET", "HEAD")
            or REGION_QUERY_PARAM not in request.GET
            or request.path_info.startswith(EXEMPT_PATH_PREFIXES)
        ):
            return None

        query = request.GET.copy()
        qid = query.pop(REGION_QUERY_PARAM)[-1]
        # request.path is decoded, so re-escape it; a leading "//" would send
        # the visitor to another host.
        url = escape_leading_slashes(escape_uri_path(request.path))
        if query:
            url = f"{url}?{query.urlencode()}"
        response = HttpResponseRedirect(url)

        if (
            looks_like_qid(qid)
            and Region.objects.filter(wikidata_item__wikidata_id=qid).exists()
        ):
            response.set_cookie(
                REGION_COOKIE_NAME,
                qid,
                max_age=REGION_COOKIE_MAX_AGE,
                samesite="Lax",
            )
        return response
