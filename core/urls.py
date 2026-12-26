# core/urls.py

from django.urls import path
from . import views

# app_name = "core"

urlpatterns = [
    path('', views.home, name='home'),
    path('about/', views.about, name='about'),
    path('features/', views.features, name='features'),
    path('pricing/', views.pricing, name='pricing'),
    path('contact/', views.contact, name='contact'),
    path('faq/', views.faq, name='faq'),
    path('privacy/', views.privacy, name='privacy'),
    path('terms/', views.terms, name='terms'),
    path('site-logo/', views.site_logo_view, name='site_logo'),

    # Google Drive personal / institutional backup
    path('google-drive/connect/', views.gdrive_connect, name='gdrive_connect'),
    path('google-drive/callback/', views.gdrive_callback, name='gdrive_callback'),
    path('google-drive/sync-now/', views.gdrive_sync_now, name='gdrive_sync_now'),
    path('google-drive/toggle-auto/', views.gdrive_toggle_auto, name='gdrive_toggle_auto'),
    path('google-drive/disconnect/', views.gdrive_disconnect, name='gdrive_disconnect'),
    path('google-drive/download-zip/', views.gdrive_download_zip, name='gdrive_download_zip'),
]
