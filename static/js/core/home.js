/* Homepage-only navigation refinements. The shared base script owns the menu toggle. */
document.addEventListener('DOMContentLoaded', () => {
  const nav = document.getElementById('mainNav');
  const toggle = document.getElementById('hamburgerBtn');
  if (!nav || !toggle) return;

  const closeMenu = () => {
    nav.classList.remove('mobile-open');
    toggle.classList.remove('open');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.setAttribute('aria-label', 'Open navigation menu');
  };

  nav.querySelectorAll('a').forEach(link => {
    link.addEventListener('click', () => {
      if (window.matchMedia('(max-width: 820px)').matches) closeMenu();
    });
  });

  toggle.addEventListener('click', () => {
    const isOpen = toggle.getAttribute('aria-expanded') === 'true';
    toggle.setAttribute('aria-label', isOpen ? 'Close navigation menu' : 'Open navigation menu');
  });

  new MutationObserver(() => {
    const isOpen = toggle.getAttribute('aria-expanded') === 'true';
    toggle.setAttribute('aria-label', isOpen ? 'Close navigation menu' : 'Open navigation menu');
  }).observe(toggle, { attributes: true, attributeFilter: ['aria-expanded'] });

  window.matchMedia('(min-width: 821px)').addEventListener?.('change', closeMenu);
});
