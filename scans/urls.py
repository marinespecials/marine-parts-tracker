from django.urls import path

from . import views

app_name = 'scans'

urlpatterns = [
    path('', views.inbox, name='inbox'),
    path('batch/<int:batch_id>/', views.batch_view, name='batch'),
    path('batch/<int:batch_id>/cancel/', views.batch_cancel, name='batch_cancel'),
    path('doc/<int:doc_id>/thumb/', views.doc_thumb, name='thumb'),
    path('doc/<int:doc_id>/pdf/', views.doc_pdf, name='pdf'),
    path('doc/<int:doc_id>/save/', views.doc_save, name='save'),
    path('doc/<int:doc_id>/join/', views.doc_join, name='join'),
    path('doc/<int:doc_id>/delete/', views.doc_delete, name='delete'),
    path('file-ready/', views.file_ready, name='file_ready'),
    path('download/', views.download_ready, name='download'),
    path('drive/connect/', views.drive_connect, name='drive_connect'),
    path('drive/callback/', views.drive_callback, name='drive_callback'),
    path('drive/disconnect/', views.drive_disconnect, name='drive_disconnect'),
]
