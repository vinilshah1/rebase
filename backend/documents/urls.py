from django.urls import path

from . import views

urlpatterns = [
    path("workspace/tree", views.tree),
    path("folders", views.create_folder),
    path("folders/<uuid:folder_id>", views.folder_detail),
    path("documents", views.create_document),
    path("documents/shared", views.shared_documents),
    path("documents/<uuid:document_id>", views.document_detail),
    path("documents/<uuid:document_id>/permissions", views.permissions),
    path("documents/<uuid:document_id>/permissions/<uuid:user_id>", views.permission_detail),
    path("users/lookup", views.lookup_user),
]
