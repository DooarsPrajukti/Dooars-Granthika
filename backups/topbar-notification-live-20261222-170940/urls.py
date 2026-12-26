from django.urls import path
from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.admin_dashboard, name="admin_dashboard"),
    path("notifications/", views.notifications_page, name="notifications"),
    path("notifications/read-all/", views.mark_all_notifications_read, name="notifications_read_all"),
    path("notifications/<int:pk>/read/", views.mark_notification_read, name="notification_read"),
    path("prebookings/<int:pk>/status/", views.update_prebooking_status, name="update_prebooking_status"),
    path("live/prebookings/", views.prebookings_live_fragment, name="prebookings_live_fragment"),
    path("live/notification-badge/", views.notification_badge_fragment, name="notification_badge_fragment"),
]