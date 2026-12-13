"""Public production HTTP routes."""

from django.urls import path

from accounts import views

urlpatterns = [
    path("api/v1/auth/csrf", views.csrf),
    path("api/v1/auth/signup", views.signup),
    path("api/v1/auth/login", views.sign_in),
    path("api/v1/auth/logout", views.sign_out),
    path("api/v1/auth/me", views.me),
]
