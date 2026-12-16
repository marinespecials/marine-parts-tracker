from django.urls import path

from . import views

app_name = 'books'

urlpatterns = [
    path('', views.overview, name='overview'),
    path('entries/', views.entry_list, name='entries'),
    path('entries/export/', views.export_entries, name='export'),
    path('entries/new/', views.entry_new, name='entry_new'),
    path('entries/<int:entry_id>/', views.entry_edit, name='entry_edit'),
    path('entries/<int:entry_id>/delete/', views.entry_delete, name='entry_delete'),
    path('import/', views.import_books, name='import'),
]
