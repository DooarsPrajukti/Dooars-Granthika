from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.utils.crypto import get_random_string
from django.utils import timezone
from datetime import timedelta


# ── Numeric formatting helper ──────────────────────────────────────────────
def format_decimal_days(val) -> str:
    """Format Decimal/number day durations cleanly (e.g. 14.0000 -> '14', 0.0006 -> '0.0006')."""
    if val is None:
        return "14"
    d = Decimal(str(val))
    if d == d.to_integral_value():
        return str(int(d))
    return format(d, "f").rstrip("0").rstrip(".")


# ==========================================================
# 🏛 LIBRARY MODEL (CORE PROFILE)
# ==========================================================
class Library(models.Model):

    INSTITUTE_TYPE_CHOICES = [
        ("Primary Categories", [
            ("Institution",      "Institutional Library"),
            ("government_rural", "Government – Rural"),
            ("government_urban", "Government – Urban"),
            ("national_library", "National Library (জাতীয় গ্রন্থাগার)"),
            ("academic_library", "Academic Library (শিক্ষাপ্রতিষ্ঠানের গ্রন্থাগার)"),
            ("special_library",  "Special Library (বিশেষায়িত গ্রন্থাগার)"),
            ("public_library",   "Public Library (জনসাধারণের গ্রন্থাগার)"),
        ]),
        ("Academic Library Sub-Types", [
            ("school_library",                 "School Library"),
            ("college_library",                "College Library"),
            ("university_library",             "University Library"),
            ("professional_technical_library", "Professional / Technical Institution Library"),
            ("research_institution_library",   "Research Institution Library"),
            ("open_distance_learning_library", "Open / Distance Learning Support Library"),
        ]),
        ("Public Library Network & Administrative Tiers", [
            ("national_repository",         "National-level Public Access / Repository"),
            ("state_central_library",       "State Central Library"),
            ("regional_divisional_library", "Regional / Divisional Library"),
            ("district_library",            "District Library"),
            ("sub_divisional_library",      "Sub-divisional Library"),
            ("town_city_library",           "Town / City Library"),
            ("block_library",               "Block Library"),
            ("panchayat_library",           "Panchayat Library"),
            ("village_rural_primary_library", "Village / Rural / Primary Unit Library"),
            ("branch_area_library",         "Branch / Area Library"),
            ("community_library",           "Community Library / Reading Room"),
            ("mobile_library",              "Mobile Library"),
        ]),
        ("Special Libraries (Subject & Sector)", [
            ("govt_department_library",           "Government Department Library"),
            ("parliamentary_legislative_library", "Parliamentary / Legislative Library"),
            ("law_court_library",                 "Law / Court Library"),
            ("medical_health_library",            "Medical / Health Library"),
            ("nursing_pharmacy_library",          "Nursing / Pharmacy Library"),
            ("engineering_technical_library",     "Engineering / Technical Library"),
            ("science_technology_library",        "Science & Technology Library"),
            ("agriculture_veterinary_library",    "Agriculture / Veterinary Library"),
            ("business_commerce_library",         "Business / Commerce / Economics Library"),
            ("corporate_industrial_library",      "Corporate / Industrial Library"),
            ("banking_finance_library",           "Banking / Finance Library"),
            ("defence_military_library",          "Defence / Military Library"),
            ("police_security_library",           "Police / Security Library"),
            ("prison_library",                    "Prison Library"),
            ("museum_art_cultural_library",       "Museum / Art / Cultural Library"),
            ("music_performing_arts_library",     "Music / Performing Arts Library"),
            ("religious_theological_library",     "Religious / Theological Library"),
            ("news_media_library",                "News / Media Library"),
            ("archive_historical_library",        "Archive / Historical Library"),
            ("patent_standards_centre",           "Patent / Standards / Documentation Centre"),
            ("ngo_association_library",           "NGO / Association / Society Library"),
        ]),
        ("Readers & Special Services", [
            ("childrens_library",            "Children's Library"),
            ("teen_youth_library",           "Teen / Youth Library"),
            ("women_focused_library",        "Women-focused Library / Resource Centre"),
            ("senior_citizens_library",      "Senior Citizens' Reading Service"),
            ("visual_impairment_library",    "Library for Persons with Visual Impairment"),
            ("accessible_disability_library","Accessible / Disability Support Library"),
            ("hospital_patient_library",     "Hospital Patient Library"),
            ("adult_literacy_library",       "Adult Literacy / Neo-literate Library"),
            ("language_community_collection","Language / Community-specific Collection"),
        ]),
        ("Collection & Technology Models", [
            ("physical_traditional_library", "Physical / Traditional Library"),
            ("electronic_library",           "Electronic Library"),
            ("digital_library",              "Digital Library"),
            ("virtual_online_library",       "Virtual / Online Library"),
            ("hybrid_library",               "Hybrid Library"),
            ("institutional_repository",     "Institutional Repository"),
            ("e_library_service",            "E-Library / E-Resource Service"),
            ("open_access_library",          "Open Access Library Service"),
        ]),
        ("Ownership & Governance Models", [
            ("government_run",             "Government-run Library"),
            ("government_sponsored_aided", "Government-sponsored / Aided Library"),
            ("private_owned",              "Private / Individually Owned Library"),
            ("trust_foundation_run",       "Trust / Foundation-run Library"),
            ("ngo_society_managed",        "NGO / Society / Association-run Library"),
            ("community_managed",          "Community-managed Library"),
            ("corporate_managed",          "Corporate-managed Library"),
            ("institution_managed",        "Institution-managed Library"),
        ]),
    ]

    ACADEMIC_INSTITUTE_TYPES = frozenset({
        "Institution",
        "academic_library",
        "school_library",
        "college_library",
        "university_library",
        "professional_technical_library",
        "research_institution_library",
        "open_distance_learning_library",
        "institution_managed",
    })

    @classmethod
    def valid_institute_types(cls):
        values = set()
        for entry in cls.INSTITUTE_TYPE_CHOICES:
            if isinstance(entry[1], (list, tuple)):
                for code, _ in entry[1]:
                    values.add(code)
            else:
                values.add(entry[0])
        return values

    @property
    def is_academic_institution(self) -> bool:
        return self.institute_type in self.ACADEMIC_INSTITUTE_TYPES

    @property
    def is_school_library(self) -> bool:
        return self.institute_type == "school_library"

    @property
    def allowed_member_roles(self) -> list[tuple[str, str]]:
        """Return (code, label) role/category choices permitted for this library type."""
        if self.is_academic_institution:
            return [("student", "Student"), ("teacher", "Teacher")]
        return [("general", "General Member")]

    @property
    def allowed_role_codes(self) -> tuple[str, ...]:
        """Return tuple of permitted role/category codes for this library type."""
        return tuple(code for code, _ in self.allowed_member_roles)

    phone_validator = RegexValidator(
        regex=r"^\+?[\d\s\-(). ]{7,20}$",
        message="Enter a valid phone number (7–20 digits, optional country code)."
    )

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="library"
    )

    library_code = models.CharField(
        max_length=20,
        unique=True,
        blank=True,
        db_index=True
    )

    library_logo      = models.BinaryField(blank=True, null=True)
    library_logo_mime = models.CharField(max_length=50, blank=True, null=True)

    library_name   = models.CharField(max_length=255)
    institute_name = models.CharField(max_length=255)

    institute_type = models.CharField(
        max_length=50,
        choices=INSTITUTE_TYPE_CHOICES,
        default="Institution"
    )

    institute_email = models.EmailField(db_index=True)
    phone_number = models.CharField(
        max_length=20,
        blank=True,
        null=True,
        validators=[phone_validator],
    )

    address  = models.TextField()
    district = models.CharField(max_length=100)
    state    = models.CharField(max_length=100)
    country  = models.CharField(max_length=100)

    terms_accepted_version      = models.CharField(max_length=20, blank=True, default="")
    terms_accepted_at           = models.DateTimeField(null=True, blank=True)
    declaration_acknowledgements = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if self.institute_email:
            self.institute_email = self.institute_email.strip().lower()
        if self.pk:
            existing_code = (
                Library.objects.filter(pk=self.pk)
                .values_list("library_code", flat=True)
                .first()
            )
            if existing_code:
                self.library_code = existing_code
        if not self.library_code:
            while True:
                random_part = get_random_string(4).upper()
                code = f"DG-{random_part}"
                if not Library.objects.filter(library_code=code).exists():
                    self.library_code = code
                    break
        super().save(*args, **kwargs)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.library_name} ({self.library_code})"


# ==========================================================
# 📚 LIBRARY RULE SETTINGS
# ==========================================================
class LibraryRuleSettings(models.Model):

    library = models.OneToOneField(
        Library,
        on_delete=models.CASCADE,
        related_name="rules"
    )

    late_fine = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)]
    )

    # Supports both integer and fractional days (e.g. 14, 0.5, 0.0006)
    borrowing_period = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        default=Decimal("14.0000"),
        validators=[MinValueValidator(Decimal("0.0001")), MaxValueValidator(Decimal("365.0000"))],
    )

    # ── Per-role borrow limits — captured during first-time setup ──
    student_borrow_limit = models.PositiveIntegerField(
        default=3,
        validators=[MinValueValidator(1), MaxValueValidator(50)],
        help_text="Max books a student member can borrow at once."
    )

    teacher_borrow_limit = models.PositiveIntegerField(
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(50)],
        help_text="Max books a teacher / faculty member can borrow at once."
    )
    # ──────────────────────────────────────────────────────────────

    max_books_per_member = models.PositiveIntegerField(
        default=3,
        validators=[MinValueValidator(1)]
    )

    max_renewal_count = models.PositiveIntegerField(default=1)
    grace_period      = models.PositiveIntegerField(default=0)

    lost_book_charge_formula = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )

    # Toggles
    auto_fine             = models.BooleanField(default=True)
    allow_renewal         = models.BooleanField(default=True)
    allow_partial_payment = models.BooleanField(default=False)
    auto_mark_lost        = models.BooleanField(default=False)
    allow_advance_booking = models.BooleanField(default=False)

    # ── Overdue fine payment due date & interest ──────────────────
    FINE_INTEREST_DAILY   = "daily"
    FINE_INTEREST_MONTHLY = "monthly"
    FINE_INTEREST_BASIS_CHOICES = [
        (FINE_INTEREST_MONTHLY, "Per Month (%)"),
        (FINE_INTEREST_DAILY,   "Per Day (%)"),
    ]

    enable_fine_interest = models.BooleanField(
        default=False,
        help_text="Charge interest on unpaid fines after the fine payment due date passes.",
    )
    fine_due_days = models.PositiveIntegerField(
        default=7,
        validators=[MinValueValidator(0), MaxValueValidator(365)],
        help_text="Number of days after a fine is generated before interest begins accruing.",
    )
    fine_interest_rate = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("100.00"))],
        help_text="Percentage interest rate charged on overdue unpaid fines.",
    )
    fine_interest_basis = models.CharField(
        max_length=12,
        choices=FINE_INTEREST_BASIS_CHOICES,
        default=FINE_INTEREST_MONTHLY,
    )

    # ── First-time setup fields ───────────────────────────────────
    timezone = models.CharField(
        max_length=60,
        default="Asia/Kolkata",
        blank=True,
    )

    working_days = models.CharField(
        max_length=50,
        default="Mon,Tue,Wed,Thu,Fri",
        blank=True,
    )

    is_setup_complete = models.BooleanField(default=False)
    # ─────────────────────────────────────────────────────────────

    def __str__(self):
        return f"Rules - {self.library.library_name}"

    @property
    def working_days_list(self):
        """Return working days as a Python list, e.g. ['Mon', 'Tue', ...]"""
        return [d.strip() for d in self.working_days.split(",") if d.strip()]

    @property
    def borrowing_period_display(self) -> str:
        return format_decimal_days(self.borrowing_period)

    @property
    def late_fine_display(self):
        if self.late_fine == 0:
            return "No fine"
        return f"₹{self.late_fine:.2f}/day"


# ==========================================================
# 👥 MEMBER SETTINGS
# ==========================================================
class MemberSettings(models.Model):

    library = models.OneToOneField(
        Library,
        on_delete=models.CASCADE,
        related_name="member_settings"
    )

    student_borrow_limit      = models.PositiveIntegerField(default=0)
    teacher_borrow_limit      = models.PositiveIntegerField(default=0)
    member_borrow_limit       = models.PositiveIntegerField(default=0,
        help_text="Max books a general member can borrow at once (used for non-Institution types).")
    membership_validity_days  = models.PositiveIntegerField(default=365)
    membership_fee            = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Membership fee (INR) charged during non-academic member self-registration.",
    )

    monthly_membership_fee = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Monthly recurring membership fee (INR) for general members.",
    )

    allow_self_registration   = models.BooleanField(default=False)
    require_admin_approval    = models.BooleanField(default=True)
    enable_member_id_download = models.BooleanField(default=True)
    enable_paper_card         = models.BooleanField(
        default=True,
        help_text="Enable Normal Paper Membership Card (A5 Landscape Foldable).",
    )
    enable_pvc_card           = models.BooleanField(
        default=True,
        help_text="Enable PVC Membership Card (CR80 Double-Sided Front & Back).",
    )
    enable_digital_card       = models.BooleanField(
        default=True,
        help_text="Enable Digital Membership Card (Single-Sided Screen & PDF).",
    )
    allow_profile_edit        = models.BooleanField(default=True)

    def __str__(self):
        return f"Member Settings - {self.library.library_name}"


# ==========================================================
# 🔐 SECURITY SETTINGS
# ==========================================================
class SecuritySettings(models.Model):

    library = models.OneToOneField(
        Library,
        on_delete=models.CASCADE,
        related_name="security"
    )

    two_factor_auth             = models.BooleanField(default=False)
    lock_after_failed_attempts  = models.BooleanField(default=True)
    force_password_reset        = models.BooleanField(default=False)
    login_email_notification    = models.BooleanField(default=True)
    allow_multiple_device_login = models.BooleanField(default=True)

    failed_login_attempts_limit = models.PositiveIntegerField(
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(20)]
    )

    def __str__(self):
        return f"Security - {self.library.library_name}"


# ==========================================================
# 🔔 NOTIFICATION SETTINGS
# ==========================================================
class NotificationSettings(models.Model):

    library = models.OneToOneField(
        Library,
        on_delete=models.CASCADE,
        related_name="notifications"
    )

    email_overdue_reminder = models.BooleanField(default=True)
    sms_reminder           = models.BooleanField(default=False)
    monthly_usage_report   = models.BooleanField(default=True)
    weekly_database_backup = models.BooleanField(default=True)
    daily_activity_summary = models.BooleanField(default=False)

    def __str__(self):
        return f"Notifications - {self.library.library_name}"


# ==========================================================
# 🎨 APPEARANCE SETTINGS
# ==========================================================
class AppearanceSettings(models.Model):

    library = models.OneToOneField(
        Library,
        on_delete=models.CASCADE,
        related_name="appearance"
    )

    dark_mode            = models.BooleanField(default=False)
    compact_view         = models.BooleanField(default=False)
    dashboard_animation  = models.BooleanField(default=True)
    show_welcome_message = models.BooleanField(default=True)

    primary_color = models.CharField(max_length=20, default="#2563eb")

    def __str__(self):
        return f"Appearance - {self.library.library_name}"


# ==========================================================
# 💳 SUBSCRIPTION MODEL (SAAS READY)
# ==========================================================
class Subscription(models.Model):

    PLAN_CHOICES = [
        ("free",       "Free"),
        ("basic",      "Basic"),
        ("silver",     "Silver"),
        ("gold",       "Gold"),
        ("pro",        "Pro"),
        ("enterprise", "Enterprise"),
    ]

    library = models.OneToOneField(
        Library,
        on_delete=models.CASCADE,
        related_name="subscription"
    )

    plan = models.CharField(
        max_length=20,
        choices=PLAN_CHOICES,
        default="free"
    )

    start_date  = models.DateField(default=timezone.now)
    expiry_date = models.DateField()
    is_active   = models.BooleanField(default=False)

    def is_expired(self):
        return self.expiry_date < timezone.now().date()

    def save(self, *args, **kwargs):
        if not self.expiry_date:
            days = 36500 if self.plan == "free" else 30
            self.expiry_date = timezone.now().date() + timedelta(days=days)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.library.library_name} - {self.plan}"


# ==========================================================
# 🔁 AUTO CREATE DEFAULT SETTINGS
# ==========================================================
from django.db.models.signals import post_save
from django.dispatch import receiver


@receiver(post_save, sender=Library)
def create_default_settings(sender, instance, created, **kwargs):
    if created:
        LibraryRuleSettings.objects.create(library=instance)
        MemberSettings.objects.create(library=instance)
        SecuritySettings.objects.create(library=instance)
        NotificationSettings.objects.create(library=instance)
        AppearanceSettings.objects.create(library=instance)
        Subscription.objects.create(
            library=instance,
            plan="free",
            expiry_date=timezone.now().date() + timedelta(days=36500),
            is_active=False,
        )