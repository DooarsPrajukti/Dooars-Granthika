"""
Default Staff Role Blueprint for Dooars Granthika.

Seeded automatically via migration, when the roles table is empty, or via
the "Restore Default Roles" action on /superuser/roles/.
Custom roles can always be added alongside these defaults.
"""

from .models import STAFF_PERMISSION_KEYS


def _perm_set(**enabled):
    """Return a full permission dict with explicit True/False for every known key."""
    return {key: bool(enabled.get(key, False)) for key in STAFF_PERMISSION_KEYS}


_OWNER_PERMS = _perm_set(**{k: True for k in STAFF_PERMISSION_KEYS})

_TECH_LEAD_PERMS = _perm_set(
    can_view_technical=True,
    can_view_libraries=True,
    can_view_subscriptions=True,
    can_view_reports=True,
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_TECH_MGR_PERMS = _perm_set(
    can_view_technical=True,
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_TECH_STAFF_PERMS = _perm_set(
    can_view_technical=True,
    can_view_tasks=True,
)

_FIN_LEAD_PERMS = _perm_set(
    can_view_subscriptions=True,
    can_view_billing=True,
    can_manage_billing=True,
    can_view_reports=True,
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_FIN_MGR_PERMS = _perm_set(
    can_view_subscriptions=True,
    can_view_billing=True,
    can_manage_billing=True,
    can_view_reports=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_FIN_STAFF_PERMS = _perm_set(
    can_view_billing=True,
    can_view_tasks=True,
)

_OPS_LEAD_PERMS = _perm_set(
    can_view_libraries=True,
    can_manage_libraries=True,
    can_view_subscriptions=True,
    can_manage_subscriptions=True,
    can_view_reports=True,
    can_view_staff=True,
    can_manage_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_OPS_MGR_PERMS = _perm_set(
    can_view_libraries=True,
    can_manage_libraries=True,
    can_view_subscriptions=True,
    can_view_reports=True,
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_OPS_STAFF_PERMS = _perm_set(
    can_view_libraries=True,
    can_view_subscriptions=True,
    can_view_tasks=True,
)

_MKT_LEAD_PERMS = _perm_set(
    can_view_libraries=True,
    can_view_reports=True,
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_MKT_MGR_PERMS = _perm_set(
    can_view_libraries=True,
    can_view_reports=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_MKT_STAFF_PERMS = _perm_set(
    can_view_libraries=True,
    can_view_tasks=True,
)

_SUPPORT_LEAD_PERMS = _perm_set(
    can_view_libraries=True,
    can_view_subscriptions=True,
    can_view_reports=True,
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_SUPPORT_MGR_PERMS = _perm_set(
    can_view_libraries=True,
    can_view_subscriptions=True,
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_SUPPORT_STAFF_PERMS = _perm_set(
    can_view_libraries=True,
    can_view_subscriptions=True,
    can_view_tasks=True,
)

_QA_LEAD_PERMS = _perm_set(
    can_view_technical=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_QA_STAFF_PERMS = _perm_set(
    can_view_technical=True,
    can_view_tasks=True,
)

_DESIGN_LEAD_PERMS = _perm_set(
    can_view_staff=True,
    can_view_tasks=True,
    can_manage_tasks=True,
)
_DESIGN_STAFF_PERMS = _perm_set(
    can_view_tasks=True,
)

_INTERN_PERMS = _perm_set(
    can_view_tasks=True,
)


DEFAULT_STAFF_ROLES = [
    # Level 0 — Executive / Protected Founders
    {
        'name': 'Founder / Main Admin',
        'slug': 'founder-main-admin',
        'level': 0,
        'department': 'executive',
        'description': (
            'Highest platform authority. Controls company governance, protected staff administration, '
            'roles, platform settings, branding, subscriptions, billing oversight and technical governance. '
            'Critical actions must be audited.'
        ),
        'permissions': _OWNER_PERMS,
    },
    {
        'name': 'Co-Founder / Director',
        'slug': 'co-founder-director',
        'level': 0,
        'department': 'executive',
        'description': (
            'Founder-level oversight of platform and company operations. Has the approved founder permission set, '
            'with protected controls preventing unilateral removal or downgrading of another Level 0 founder.'
        ),
        'permissions': _OWNER_PERMS,
    },
    # Level 1 — Executive Functional Heads
    {
        'name': 'Chief Technology Officer (CTO)',
        'slug': 'chief-technology-officer-cto',
        'level': 1,
        'department': 'tech',
        'description': (
            'Responsible for application architecture, infrastructure, system health, security engineering, '
            'releases, backups and technical incident response. Financial and commercial records remain outside the default remit.'
        ),
        'permissions': _TECH_LEAD_PERMS,
    },
    {
        'name': 'Chief Financial Officer (CFO)',
        'slug': 'chief-financial-officer-cfo',
        'level': 1,
        'department': 'finance',
        'description': (
            'Responsible for subscription revenue, invoices, billing transactions, payment reconciliation, '
            'reminders and financial reports. Does not receive production infrastructure or staff-role administration rights.'
        ),
        'permissions': _FIN_LEAD_PERMS,
    },
    {
        'name': 'Chief Operating Officer (COO)',
        'slug': 'chief-operating-officer-coo',
        'level': 1,
        'department': 'operations',
        'description': (
            'Responsible for operating procedures, library onboarding coordination, operational performance, '
            'staff task allocation and service delivery. Cannot change pricing, payment records or technical settings by default.'
        ),
        'permissions': _OPS_LEAD_PERMS,
    },
    {
        'name': 'Chief Marketing Officer (CMO)',
        'slug': 'chief-marketing-officer-cmo',
        'level': 1,
        'department': 'sales',
        'description': (
            'Responsible for marketing strategy, sales pipeline, campaigns, customer acquisition and approved '
            'public-facing content. Cannot access confidential billing details or system configuration.'
        ),
        'permissions': _MKT_LEAD_PERMS,
    },
    {
        'name': 'Head of Customer Relations',
        'slug': 'head-of-customer-relations',
        'level': 1,
        'department': 'support',
        'description': (
            'Responsible for customer communication, service standards, escalations, onboarding guidance and '
            'support team performance. Customer data must be limited to what is needed for each case.'
        ),
        'permissions': _SUPPORT_LEAD_PERMS,
    },
    # Level 2 — Department Managers & Leads
    {
        'name': 'Technical Lead',
        'slug': 'technical-lead',
        'level': 2,
        'department': 'tech',
        'description': (
            'Coordinates engineering work, technical tasks, code review and release readiness. '
            'Technical management permissions should be limited to approved environments and assigned systems.'
        ),
        'permissions': _TECH_MGR_PERMS,
    },
    {
        'name': 'Finance Manager',
        'slug': 'finance-manager',
        'level': 2,
        'department': 'finance',
        'description': (
            'Prepares and checks invoices, billing entries, payment records and reminders. '
            'High-value adjustments, refunds and write-offs require Founder approval.'
        ),
        'permissions': _FIN_MGR_PERMS,
    },
    {
        'name': 'Operations Manager',
        'slug': 'operations-manager',
        'level': 2,
        'department': 'operations',
        'description': (
            'Coordinates operational staff, library activation checklists, service status and operational reporting. '
            'Destructive tenant actions require Founder approval.'
        ),
        'permissions': _OPS_MGR_PERMS,
    },
    {
        'name': 'Marketing Manager',
        'slug': 'marketing-manager',
        'level': 2,
        'department': 'sales',
        'description': (
            'Executes campaigns, prepares content and tracks marketing performance under CMO approval. '
            'Publishing rights should be separately granted.'
        ),
        'permissions': _MKT_MGR_PERMS,
    },
    {
        'name': 'Support Manager',
        'slug': 'support-manager',
        'level': 2,
        'department': 'support',
        'description': (
            'Assigns support work, reviews escalations and monitors response quality. '
            'May view only the library and subscription details needed to resolve a case.'
        ),
        'permissions': _SUPPORT_MGR_PERMS,
    },
    {
        'name': 'QA Lead',
        'slug': 'qa-lead',
        'level': 2,
        'department': 'qa',
        'description': (
            'Maintains test coverage, release checklists and quality reports. '
            'Uses test or staging environments; production data access is not granted by default.'
        ),
        'permissions': _QA_LEAD_PERMS,
    },
    {
        'name': 'Design Lead',
        'slug': 'design-lead',
        'level': 2,
        'department': 'design',
        'description': (
            'Maintains interface design consistency and approves design assets. '
            'Can prepare branding changes but does not publish company-wide settings without approval.'
        ),
        'permissions': _DESIGN_LEAD_PERMS,
    },
    # Level 3 — Specialists & Executives
    {
        'name': 'Senior Developer',
        'slug': 'senior-developer',
        'level': 3,
        'department': 'tech',
        'description': (
            'Delivers approved technical work and reviews code changes. '
            'No access to role administration, global billing, platform-wide exports, production secrets or system configuration.'
        ),
        'permissions': _TECH_STAFF_PERMS,
    },
    {
        'name': 'Developer',
        'slug': 'developer',
        'level': 3,
        'department': 'tech',
        'description': (
            'Implements assigned features and fixes in approved environments. '
            'No access to role administration, global billing, platform-wide exports or system-wide configuration.'
        ),
        'permissions': _TECH_STAFF_PERMS,
    },
    {
        'name': 'Finance Executive',
        'slug': 'finance-executive',
        'level': 3,
        'department': 'finance',
        'description': (
            'Performs assigned invoice, payment-record and reconciliation tasks. '
            'No access to role administration, unapproved refunds or system-wide configuration.'
        ),
        'permissions': _FIN_STAFF_PERMS,
    },
    {
        'name': 'Sales & Marketing Executive',
        'slug': 'sales-marketing-executive',
        'level': 3,
        'department': 'sales',
        'description': (
            'Handles assigned leads, outreach and campaign operations. '
            'No access to confidential billing details, role administration or system configuration.'
        ),
        'permissions': _MKT_STAFF_PERMS,
    },
    {
        'name': 'Customer Support Executive',
        'slug': 'customer-support-executive',
        'level': 3,
        'department': 'support',
        'description': (
            'Responds to customer requests using approved, limited customer data. '
            'No access to global billing, role administration or system configuration.'
        ),
        'permissions': _SUPPORT_STAFF_PERMS,
    },
    {
        'name': 'Operations Executive',
        'slug': 'operations-executive',
        'level': 3,
        'department': 'operations',
        'description': (
            'Performs library onboarding and operational checklist tasks. '
            'No access to plan pricing, global billing, role administration or technical settings.'
        ),
        'permissions': _OPS_STAFF_PERMS,
    },
    {
        'name': 'QA Engineer',
        'slug': 'qa-engineer',
        'level': 3,
        'department': 'qa',
        'description': 'Runs test cases and reports defects; no production configuration access.',
        'permissions': _QA_STAFF_PERMS,
    },
    {
        'name': 'UI/UX Designer',
        'slug': 'uiux-designer',
        'level': 3,
        'department': 'design',
        'description': 'Creates screens and assets; may preview but not publish platform branding.',
        'permissions': _DESIGN_STAFF_PERMS,
    },
    # Level 4 — Intern / Trainee
    {
        'name': 'Intern / Trainee',
        'slug': 'intern-trainee',
        'level': 4,
        'department': 'tech',
        'description': (
            'Receives assigned tasks, training material and minimum read-only access. '
            'No personal-data exports, approvals, billing changes, production settings or staff administration.'
        ),
        'permissions': _INTERN_PERMS,
    },
]

DEFAULT_STAFF_ROLE_SLUGS = {r['slug'] for r in DEFAULT_STAFF_ROLES}


def ensure_default_staff_roles(only_if_empty=False, model_cls=None):
    """
    Ensure all default roles from the blueprint exist in StaffRole.
    When `only_if_empty=True`, returns immediately if at least one role already exists.
    Returns count of newly created roles.
    """
    if model_cls is None:
        from .models import StaffRole
        model_cls = StaffRole

    if only_if_empty and model_cls.objects.exists():
        return 0

    created = 0
    for spec in DEFAULT_STAFF_ROLES:
        existing = (
            model_cls.objects.filter(slug=spec['slug']).first()
            or model_cls.objects.filter(name=spec['name']).first()
        )
        if existing is None:
            model_cls.objects.create(
                name=spec['name'],
                slug=spec['slug'],
                department=spec['department'],
                level=spec['level'],
                description=spec['description'],
                permissions=dict(spec['permissions']),
                is_active=True,
            )
            created += 1
    return created
