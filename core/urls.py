from django.contrib import admin
from django.contrib.auth import views as auth_views

from accounts.views import SignIn, sign_in_code, two_step
from core.views import healthz
from django.urls import path, include
from django.views.generic import RedirectView

urlpatterns = [
    path('healthz/', healthz, name='healthz'),
    path('i18n/', include('django.conf.urls.i18n')),  # set_language (ΕΛ / EN switch)
    # the admin's own login form has no limit on guesses and no second step, so nobody reaches it
    path('admin/login/', RedirectView.as_view(pattern_name='app_hub')),
    path('admin/', admin.site.urls),
    path('login/', SignIn.as_view(), name='login'),
    path('login/code/', sign_in_code, name='sign_in_code'),
    path('account/two-step/', two_step, name='two_step'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('', include('tracker.urls')),  # Main Hub and Warehouse
    path('finance/', include('finance.urls')),  # Financial Intelligence
    path('books/', include('books.urls')),  # Έσοδα-Έξοδα
    path('jobs/', include('jobs.urls')),  # engineer's jobs calendar
]
