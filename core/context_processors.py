from types import SimpleNamespace


def site_settings(request):
    """Expose singleton SiteSettings (`site_cfg`) to every template."""
    try:
        from .models import SiteSettings, DEFAULT_FEATURE_ITEMS
        cfg = SiteSettings.get_solo()
        return {
            "site_cfg": cfg,
            "site_features": cfg.get_features_list(),
        }
    except Exception:
        fallback = SimpleNamespace(
            site_name="Dooars Granthika",
            site_tagline="Smart Library Management",
            company_name="Dooars Prajukti",
            app_version="1.0.0",
            footer_description="Smart Library Management System for the modern age.",
            footer_credits="Developed by Kunal Das, Ashim Bakshi, and Arindam Das",
            footer_login_label="Dooars-Granthika Login",
            support_email="dooarsprajukti@gmail.com",
            support_phone="+91-XXXX-XXXXXX",
            office_address="Rajabhatkhawa, Alipurduar\nWest Bengal, India",
            business_hours="Monday – Friday: 9:00 AM – 6:00 PM",
            hero_title="Welcome to Dooars Granthika",
            hero_subtitle=(
                "A smart, intuitive platform designed to simplify and modernize library management."
            ),
            features_title="Why Choose Dooars Granthika?",
            portals_title="Dedicated Portals for Every Role",
            cta_title="Ready to Transform Your Library?",
            cta_subtitle="Join hundreds of libraries already using Dooars Granthika to streamline their operations.",
            cta_button_text="Start Free Trial",
            about_header_title="About Dooars Granthika",
            about_header_subtitle="Transforming library management through innovation and technology",
            about_mission_text="",
            about_story_text="",
            contact_header_title="Get in Touch",
            contact_header_subtitle="We're here to help! Reach out for inquiries, feedback, or support.",
            get_address_lines=lambda: ["Rajabhatkhawa, Alipurduar", "West Bengal, India"],
        )
        return {
            "site_cfg": fallback,
            "site_features": [],
        }
