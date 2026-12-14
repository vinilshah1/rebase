from django.urls import path

from editing.views import EditingClientClose

from . import views

urlpatterns = [
    path("workspace/tree", views.WorkspaceTree.as_view()),
    path("folders", views.FolderCollection.as_view()),
    path("folders/<uuid:folder_id>", views.FolderDetail.as_view()),
    path("documents", views.DocumentCollection.as_view()),
    path("documents/shared", views.SharedDocuments.as_view()),
    path("documents/<uuid:document_id>", views.DocumentDetail.as_view()),
    path("documents/<uuid:document_id>/permissions", views.PermissionList.as_view()),
    path(
        "documents/<uuid:document_id>/permissions/<uuid:user_id>", views.PermissionDetail.as_view()
    ),
    path(
        "documents/<uuid:document_id>/editing-clients/<uuid:client_id>/close",
        EditingClientClose.as_view(),
    ),
    path("users/lookup", views.UserLookup.as_view()),
]
