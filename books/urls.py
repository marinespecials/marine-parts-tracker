from django.urls import path, re_path

from . import mydata_views, party_views, payment_views, price_views, views

app_name = 'books'

urlpatterns = [
    path('', views.overview, name='overview'),
    path('entries/', views.entry_list, name='entries'),
    path('entries/export/', views.export_entries, name='export'),
    path('entries/new/', views.entry_new, name='entry_new'),
    path('entries/<int:entry_id>/', views.entry_edit, name='entry_edit'),
    path('entries/<int:entry_id>/delete/', views.entry_delete, name='entry_delete'),
    path('import/', views.import_books, name='import'),
    path('payments/', payment_views.payments, name='payments'),
    path('payments/mark/', payment_views.mark, name='mark_paid'),
    path('prices/', price_views.prices, name='prices'),
    path('mydata/', mydata_views.mydata_page, name='mydata'),
    path('mydata/run/', mydata_views.mydata_run, name='mydata_run'),
    path('mydata/run/stop/', mydata_views.mydata_cancel_run, name='mydata_stop'),
    path('mydata/check/', mydata_views.mydata_check, name='mydata_check'),
    re_path(r'^(?P<which>clients|suppliers)/$', party_views.party_list, name='parties'),
    re_path(r'^(?P<which>clients|suppliers)/link/$', party_views.relink_view, name='relink'),
    re_path(r'^(?P<which>clients|suppliers)/(?P<party_id>\d+)/$', party_views.party_card, name='party'),
]
