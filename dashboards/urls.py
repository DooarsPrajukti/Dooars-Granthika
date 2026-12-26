from django.urls import path
from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.admin_dashboard, name="admin_dashboard"),
    path("notifications/", views.notifications_page, name="notifications"),
    path("notifications/read-all/", views.mark_all_notifications_read, name="notifications_read_all"),
    path("notifications/mark-seen/", views.mark_notifications_seen, name="notifications_mark_seen"),
    path("notifications/<int:pk>/read/", views.mark_notification_read, name="notification_read"),
    path("notifications/<int:pk>/open/", views.open_notification, name="notification_open"),
    path("prebookings/<int:pk>/status/", views.update_prebooking_status, name="update_prebooking_status"),
    path("live/prebookings/", views.prebookings_live_fragment, name="prebookings_live_fragment"),
    path("live/notification-badge/", views.notification_badge_fragment, name="notification_badge_fragment"),
    path("live/registrations-badge/", views.registrations_badge_fragment, name="registrations_badge_fragment"),
    path("live/topbar-notifications/", views.topbar_notifications_fragment, name="topbar_notifications_fragment"),
    path("live/site-notification/", views.site_notification_fragment, name="site_notification_fragment"),
]