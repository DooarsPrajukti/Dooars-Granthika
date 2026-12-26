from django.contrib import admin
from django.urls import path, include
from superuser import views as superuser_views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('core.urls')),
    path('authentication/', include('accounts.urls')),
    path("books/", include("books.urls")),
    path("members/", include("members.urls")),
    path("transactions/", include("transactions.urls")),
    path("reports/", include("reports.urls")),
    path("finance/", include("finance.urls")),
    path('dashboard/', include('dashboards.urls')),
    path('subscriptions/', include('subscriptions.urls')),
    path('superuser/', include('superuser.urls', namespace='superuser')),
    path('staff/login/', superuser_views.staff_login, name='company_staff_login'),
    path('portal/', include('portal.urls', namespace='portal')),
    path('api/v1/', include('api.urls', namespace='api')),
]

handler400 = 'core.error_views.bad_request_view'
handler403 = 'core.error_views.permission_denied_view'
handler404 = 'core.error_views.page_not_found_view'
handler500 = 'core.error_views.server_error_view'