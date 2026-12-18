from django.urls import path

from . import views

app_name = 'jobs'

urlpatterns = [
    path('', views.month_view, name='month'),
    path('day/<str:day>/', views.day_view, name='day'),
    path('new/', views.job_new, name='job_new'),
    path('<int:job_id>/', views.job_edit, name='job'),
    path('<int:job_id>/do/', views.job_action, name='job_action'),
    path('payments/new/', views.bill_new, name='bill_new'),
    path('payments/<int:bill_id>/', views.bill_edit, name='bill'),
    path('payments/<int:bill_id>/do/', views.bill_action, name='bill_action'),
    path('voice/', views.voice_upload, name='voice_upload'),
    path('voice/<int:note_id>/delete/', views.voice_delete, name='voice_delete'),
]
