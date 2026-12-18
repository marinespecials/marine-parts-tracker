from django.contrib import admin
from django.contrib.auth import views as auth_views

from core.views import ThrottledLoginView, healthz
from django.urls import path, include

urlpatterns = [
    path('healthz/', healthz, name='healthz'),
    path('i18n/', include('django.conf.urls.i18n')),  # set_language (ΕΛ / EN switch)
    path('admin/', admin.site.urls),
    path('login/', ThrottledLoginView.as_view(), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('', include('tracker.urls')),  # Main Hub and Warehouse
    path('finance/', include('finance.urls')),  # Financial Intelligence
    path('books/', include('books.urls')),  # Έσοδα-Έξοδα
    path('jobs/', include('jobs.urls')),  # engineer's jobs calendar
    path('scans/', include('scans.urls')),  # scan inbox
]
