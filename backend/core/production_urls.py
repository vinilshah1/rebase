"""Public production HTTP routes."""

from django.http import HttpRequest, HttpResponse
from django.urls import include, path
from django.views.defaults import page_not_found

from accounts import views

from .http import error

urlpatterns = [
    path("api/v1/auth/csrf", views.csrf),
    path("api/v1/auth/signup", views.signup),
    path("api/v1/auth/login", views.sign_in),
    path("api/v1/auth/logout", views.sign_out),
    path("api/v1/auth/me", views.me),
    path("api/v1/", include("documents.urls")),
]


def handler404(request: HttpRequest, exception: Exception) -> HttpResponse:
    if request.path.startswith("/api/v1/"):
        response = error("not_found", "Resource not found.", 404)
        response["Cache-Control"] = "no-store"
        return response
    return page_not_found(request, exception)
