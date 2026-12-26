"""subscriptions/urls.py"""

from django.urls import path
from . import views

app_name = "subscriptions"

urlpatterns = [
    # ── Tenant-facing ──────────────────────────────────────────────────────
    path("plans/",                             views.PlansView.as_view(),          name="plans"),
    path("my-subscription/",                  views.MySubscriptionView.as_view(), name="my_subscription"),
    path("invoices/<int:pk>/razorpay-order/", views.InvoiceRazorpayOrderView.as_view(), name="invoice_razorpay_order"),
    path("invoices/<int:pk>/razorpay-verify/", views.InvoiceRazorpayVerifyView.as_view(), name="invoice_razorpay_verify"),
    path("checkout/<slug:plan_slug>/",         views.CheckoutView.as_view(),       name="checkout"),
    path("payment-status/<uuid:payment_id>/",           views.PaymentStatusView.as_view(),    name="payment_status"),
    path("payment-status/<uuid:payment_id>/verify/",    views.PaymentVerifyView.as_view(),    name="payment_verify"),
    path("payment-status/<uuid:payment_id>/abort/",     views.PaymentAbortView.as_view(),     name="payment_abort"),
    path("payment-status/<uuid:payment_id>/reconcile/", views.PaymentReconcileView.as_view(), name="payment_reconcile"),
    path("webhook/razorpay/",                          views.SubscriptionRazorpayWebhookView.as_view(), name="razorpay_webhook"),
    path("api/plan/<slug:plan_slug>/",                 views.plan_detail_api,                  name="plan_api"),

    # ── Superadmin plan management ────────────────────────────────────────
    path("admin/plans/",                       views.AdminPlanListView.as_view(),   name="admin_plan_list"),
    path("admin/plans/create/",                views.AdminPlanCreateView.as_view(), name="admin_plan_create"),
    path("admin/plans/<int:pk>/edit/",         views.AdminPlanEditView.as_view(),   name="admin_plan_edit"),
    path("admin/plans/<int:pk>/delete/",       views.AdminPlanDeleteView.as_view(), name="admin_plan_delete"),
]
