"""
api/urls.py
───────────
Unified REST API router mounted at /api/v1/ alongside OpenAPI/Swagger endpoints.
"""

from django.conf import settings
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .portal_views import (
    PortalBookAcquisitionRequestViewSet,
    PortalBookViewSet,
    PortalClassroomViewSet,
    PortalClearanceViewSet,
    PortalFineSummaryAPIView,
    PortalLoanViewSet,
    PortalNotificationViewSet,
    PortalPreBookingViewSet,
)
from .views import (
    AcademicYearViewSet,
    AdminBookAcquisitionRequestViewSet,
    AdminClearanceRequestViewSet,
    BookCopyViewSet,
    BookPurchaseViewSet,
    BookViewSet,
    CategoryViewSet,
    CourseViewSet,
    DashboardSummaryAPIView,
    DepartmentViewSet,
    ExpenseViewSet,
    FineViewSet,
    GoogleDriveBackupAPIView,
    LibraryNotificationViewSet,
    MeAPIView,
    MemberViewSet,
    MissingBookViewSet,
    OTPRequestAPIView,
    OTPVerifyAPIView,
    PaymentViewSet,
    SemesterViewSet,
    StockAuditViewSet,
    SubscriptionAPIView,
    TransactionViewSet,
    VendorViewSet,
)

app_name = "api"

router = DefaultRouter()
# Books & Audits
router.register(r"categories", CategoryViewSet, basename="category")
router.register(r"books", BookViewSet, basename="book")
router.register(r"book-copies", BookCopyViewSet, basename="book-copy")
router.register(r"stock-audits", StockAuditViewSet, basename="stock-audit")
router.register(r"acquisition-requests", AdminBookAcquisitionRequestViewSet, basename="acquisition-request")

# Members & Academic Lookups
router.register(r"departments", DepartmentViewSet, basename="department")
router.register(r"courses", CourseViewSet, basename="course")
router.register(r"academic-years", AcademicYearViewSet, basename="academic-year")
router.register(r"semesters", SemesterViewSet, basename="semester")
router.register(r"members", MemberViewSet, basename="member")
router.register(r"clearance-requests", AdminClearanceRequestViewSet, basename="clearance-request")

# Transactions
router.register(r"transactions", TransactionViewSet, basename="transaction")
router.register(r"missing-books", MissingBookViewSet, basename="missing-book")

# Finance
router.register(r"fines", FineViewSet, basename="fine")
router.register(r"payments", PaymentViewSet, basename="payment")
router.register(r"expenses", ExpenseViewSet, basename="expense")
router.register(r"vendors", VendorViewSet, basename="vendor")
router.register(r"book-purchases", BookPurchaseViewSet, basename="book-purchase")

# Notifications
router.register(r"notifications", LibraryNotificationViewSet, basename="library-notification")

# Portal endpoints
router.register(r"portal/books", PortalBookViewSet, basename="portal-book")
router.register(r"portal/loans", PortalLoanViewSet, basename="portal-loan")
router.register(r"portal/prebookings", PortalPreBookingViewSet, basename="portal-prebooking")
router.register(r"portal/clearance", PortalClearanceViewSet, basename="portal-clearance")
router.register(r"portal/book-requests", PortalBookAcquisitionRequestViewSet, basename="portal-book-request")
router.register(r"portal/classrooms", PortalClassroomViewSet, basename="portal-classroom")
router.register(r"portal/notifications", PortalNotificationViewSet, basename="portal-notification")

_doc_perm = [AllowAny] if settings.DEBUG else [IsAuthenticated]

urlpatterns = [
    # Auth (JWT + Passwordless Email OTP)
    path("auth/token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("auth/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("auth/otp/request/", OTPRequestAPIView.as_view(), name="otp_request"),
    path("auth/otp/verify/", OTPVerifyAPIView.as_view(), name="otp_verify"),
    path("auth/me/", MeAPIView.as_view(), name="me"),

    # Aggregated & Feature APIs
    path("dashboard/summary/", DashboardSummaryAPIView.as_view(), name="dashboard_summary"),
    path("subscriptions/", SubscriptionAPIView.as_view(), name="subscriptions"),
    path("google-drive/", GoogleDriveBackupAPIView.as_view(), name="google_drive"),
    path("portal/fines/", PortalFineSummaryAPIView.as_view(), name="portal_fines"),

    # OpenAPI Schema & Interactive Docs
    path("schema/", SpectacularAPIView.as_view(permission_classes=_doc_perm), name="schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api:schema", permission_classes=_doc_perm), name="swagger_ui"),
    path("redoc/", SpectacularRedocView.as_view(url_name="api:schema", permission_classes=_doc_perm), name="redoc"),

    # Router ViewSets
    path("", include(router.urls)),
]
