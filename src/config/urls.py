from django.conf import settings
from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.http import HttpRequest, HttpResponseForbidden, JsonResponse
from django.urls import include, path
from django.views.decorators.http import require_safe
from health_check.views import HealthCheckView

from catalog.api.endpoints import api as catalog_api


@require_safe
def openapi_schema(request: HttpRequest):
    if not (request.user.is_authenticated and request.user.is_active and request.user.is_staff):
        return HttpResponseForbidden("Staff access required.")
    return JsonResponse(catalog_api.get_openapi_schema())


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", catalog_api.urls),
    path("api/schema/", openapi_schema, name="schema"),
    path(
        "health/",
        HealthCheckView.as_view(checks=("health_check.checks.Database",)),
        name="health",
    ),
]

urlpatterns += i18n_patterns(
    path("i18n/", include("django.conf.urls.i18n")),
    path("", include("catalog.urls")),
    prefix_default_language=False,
)

if settings.DEBUG:
    urlpatterns += staticfiles_urlpatterns()
