"""
superuser/urls.py
=================
URL patterns for the Dooars Granthika SaaS Superuser Dashboard.
Mount at:  path('superuser/', include('superuser.urls', namespace='superuser'))
"""

from django.urls import path
from . import views

app_name = 'superuser'

urlpatterns = [

    # ── Authentication ───────────────────────────────────────
    path('login/',          views.superuser_login,    name='login'),
    path('register/',       views.superuser_register, name='register'),
    path('logout/',         views.superuser_logout,   name='logout'),
    path('staff/login/',    views.staff_login,        name='staff_login'),

    # ── Dashboard ────────────────────────────────────────────
    path('', views.dashboard, name='dashboard'),
    path('notifications/', views.notifications_feed, name='notifications_feed'),
    path('enquiries/', views.enquiries, name='enquiries'),

    # ── Libraries  (accounts.Library) ────────────────────────
    path('libraries/',
         views.libraries_list,   name='libraries_list'),
    path('libraries/<int:pk>/',
         views.library_detail,   name='library_detail'),
    path('libraries/<int:pk>/activate/',
         views.library_activate, name='library_activate'),
    path('libraries/<int:pk>/suspend/',
         views.library_suspend,  name='library_suspend'),
    path('libraries/<int:pk>/features/',
         views.library_feature_controls, name='library_feature_controls'),
    path('expense-deletions/',
         views.expense_deletion_requests, name='expense_deletion_requests'),
    path('expense-deletions/<int:pk>/action/',
         views.expense_deletion_action,   name='expense_deletion_action'),

    # ── Subscriptions  (accounts.Subscription) ───────────────
    path('subscriptions/',
         views.subscriptions_list,     name='subscriptions_list'),
    path('subscriptions/<int:pk>/',
         views.subscription_detail,    name='subscription_detail'),
    path('subscriptions/<int:pk>/activate/',
         views.activate_subscription,  name='activate_subscription'),
    path('subscriptions/<int:pk>/suspend/',
         views.suspend_subscription,   name='suspend_subscription'),
    path('subscriptions/<int:pk>/cancel/',
         views.cancel_subscription,    name='cancel_subscription'),

    # ── Plans  (superuser.Plan) ───────────────────────────────
    path('plans/',
         views.plans_list,   name='plans_list'),
    path('plans/create/',
         views.plan_create,  name='plan_create'),
    path('plans/<int:pk>/edit/',
         views.plan_edit,    name='plan_edit'),
    path('plans/<int:pk>/delete/',
         views.plan_delete,  name='plan_delete'),
    path('plans/features/', views.feature_catalog, name='feature_catalog'),
    path('plans/features/<int:pk>/edit/', views.feature_catalog_edit, name='feature_catalog_edit'),
    path('plans/common-features/', views.common_features, name='common_features'),
    path('plans/<int:pk>/duplicate/', views.plan_duplicate, name='plan_duplicate'),
    path('plans/comparison/', views.plan_comparison, name='plan_comparison'),
    path('feature-controls/', views.feature_access_hub, name='feature_access_hub'),
    path('feature-controls/global/<int:pk>/action/', views.feature_global_action, name='feature_global_action'),

    # ── Billing Transactions  (superuser.BillingTransaction) ─
    path('transactions/',
         views.transactions_list,  name='transactions_list'),
    path('transactions/<int:pk>/',
         views.transaction_detail, name='transaction_detail'),
    path('transactions/<int:pk>/retry/',
         views.transaction_retry,  name='transaction_retry'),

    # ── Invoices  (superuser.Invoice) ────────────────────────
    path('invoices/',
         views.invoices,                  name='invoices'),
    path('invoices/<int:pk>/remind/',
         views.invoice_remind,            name='invoice_remind'),
    path('invoices/<int:pk>/cash-paid/',
         views.invoice_mark_cash_paid,    name='invoice_mark_cash_paid'),
    path('invoices/<int:pk>/razorpay-order/',
         views.invoice_razorpay_order,    name='invoice_razorpay_order'),
    path('invoices/<int:pk>/razorpay-verify/',
         views.invoice_razorpay_verify,   name='invoice_razorpay_verify'),

    # ── Reports ──────────────────────────────────────────────
    path('reports/revenue/',
         views.revenue_report,  name='revenue_report'),
    path('reports/usage/',
         views.usage_overview,  name='usage_overview'),

    # ── Settings & App CMS ───────────────────────────────────
    path('settings/',
         views.settings_view,       name='settings'),
    path('settings/save/<str:section>/',
         views.settings_save,       name='settings_save'),
    path('branding-cms/',
         views.branding_cms,        name='branding_cms'),
    path('technical/',
         views.technical_overview,  name='technical_overview'),
    path('errors/',
         views.error_monitoring_list,   name='error_monitoring_list'),
    path('errors/<int:pk>/',
         views.error_monitoring_detail, name='error_monitoring_detail'),

    # ── Staff Hierarchy ───────────────────────────────────────
    path('staff/',
         views.staff_list,       name='staff_list'),
    path('staff/add/',
         views.staff_add,        name='staff_add'),
    path('staff/<int:pk>/',
         views.staff_detail,     name='staff_detail'),
    path('staff/<int:pk>/edit/',
         views.staff_edit,          name='staff_edit'),
    path('staff/<int:pk>/photo/',
         views.staff_photo,         name='staff_photo'),
    path('staff/<int:pk>/id-proof/',
         views.staff_id_proof,      name='staff_id_proof'),
    path('staff/<int:pk>/access/',
         views.staff_access_update, name='staff_access_update'),
    path('staff/<int:pk>/deactivate/',
         views.staff_deactivate,    name='staff_deactivate'),

    # ── Roles ────────────────────────────────────────────────
    path('roles/',
         views.roles_list,          name='roles_list'),
    path('roles/seed-defaults/',
         views.roles_seed_defaults, name='roles_seed_defaults'),
    path('roles/save/',
         views.role_save,           name='role_create'),
    path('roles/<int:pk>/save/',
         views.role_save,   name='role_edit'),
    path('roles/<int:pk>/delete/',
         views.role_delete, name='role_delete'),

    # ── Tasks ────────────────────────────────────────────────
    path('tasks/',
         views.tasks_list,          name='tasks_list'),
    path('tasks/save/',
         views.task_save,           name='task_create'),
    path('tasks/<int:pk>/save/',
         views.task_save,           name='task_edit'),
    path('tasks/<int:pk>/status/',
         views.task_status_update,  name='task_status_update'),
    path('tasks/<int:pk>/delete/',
         views.task_delete,         name='task_delete'),
]
