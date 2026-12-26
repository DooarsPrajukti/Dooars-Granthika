(() => {
  const root = document.getElementById('feature-builder');
  if (!root) return;
  const search = root.querySelector('#feature-search');
  const filter = root.querySelector('#feature-group-filter');
  const roleFilter = root.querySelector('#feature-role-filter');
  const groups = [...root.querySelectorAll('.feature-group')];
  const choices = [...root.querySelectorAll('.feature-choice')];
  const count = root.querySelector('#selected-feature-count');
  const updateCount = () => { count.textContent = root.querySelectorAll('input[name="selected_features"]:checked').length; };
  const dependencyWarning = root.querySelector('#feature-dependency-warning');
  const applyFilter = () => {
    const q = search.value.trim().toLowerCase();
    const selectedGroup = filter.value;
    groups.forEach(group => {
      let visible = 0;
      group.querySelectorAll('.feature-choice').forEach(choice => {
        const matchText = !q || `${choice.dataset.featureName} ${choice.dataset.featureDescription}`.includes(q);
        const matchGroup = selectedGroup === 'all' || group.dataset.featureGroup === selectedGroup;
        const roles = (choice.dataset.featureRoles || '').split(',').filter(Boolean);
        const matchRole = !roleFilter || roleFilter.value === 'all' || roles.includes(roleFilter.value);
        choice.hidden = !(matchText && matchGroup && matchRole);
        if (!choice.hidden) visible++;
      });
      group.hidden = visible === 0;
    });
  };
  root.addEventListener('change', event => {
    if (event.target.name === 'selected_features') updateCount();
    if (event.target === filter) applyFilter();
  });
  search.addEventListener('input', applyFilter);
  filter.addEventListener('change', applyFilter);
  if (roleFilter) roleFilter.addEventListener('change', applyFilter);
  root.querySelector('#feature-expand-all').addEventListener('click', () => groups.forEach(group => { if (!group.hidden) group.open = true; }));
  root.querySelector('#feature-collapse-all').addEventListener('click', () => groups.forEach(group => { group.open = false; }));
  root.querySelector('#feature-clear').addEventListener('click', () => { root.querySelectorAll('input[name="selected_features"]:not(:disabled)').forEach(input => { input.checked = false; }); updateCount(); });
  const previewButton = document.getElementById('preview-plan');
  if (previewButton) previewButton.addEventListener('click', () => document.getElementById('plan-summary')?.scrollIntoView({behavior:'smooth', block:'center'}));
  const form = root.closest('form');
  const summary = key => root.querySelector(`[data-summary="${key}"]`);
  const field = name => form && form.querySelector(`[name="${name}"]`);
  const nameInput = field('name');
  const slugInput = field('slug');
  const slugify = value => value.toLowerCase().trim().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
  if (nameInput && slugInput) {
    nameInput.addEventListener('input', () => {
      if (!slugInput.value || slugInput.dataset.generated === 'true') {
        slugInput.value = slugify(nameInput.value);
        slugInput.dataset.generated = 'true';
        updateSummary();
      }
    });
    slugInput.addEventListener('input', () => { slugInput.dataset.generated = 'false'; });
  }
  const updateSummary = () => {
    const name = field('name')?.value || 'Not set';
    const slug = field('slug')?.value || 'Not set';
    const price = field('price')?.value || 'Not set';
    const description = field('description')?.value || 'Not set';
    const billing = field('billing_cycle')?.selectedOptions?.[0]?.textContent || '';
    const duration = field('duration_days')?.value || '';
    const selectedCount = root.querySelectorAll('input[name="selected_features"]:checked').length;
    const commonIds = new Set((root.dataset.commonFeatureIds || '').split(',').filter(Boolean));
    const commonCount = commonIds.size || Number(root.dataset.commonCount || 0);
    if (summary('name')) summary('name').textContent = name;
    if (summary('slug')) summary('slug').textContent = slug;
    if (summary('price')) summary('price').textContent = price;
    if (summary('description')) summary('description').textContent = description;
    if (summary('billing')) summary('billing').textContent = billing && duration ? `${billing} / ${duration} days` : 'Not set';
    for (const [key, inputName] of [['members','max_members'],['books','max_books'],['copies','max_book_copies']]) {
      if (summary(key)) summary(key).textContent = field(inputName)?.value || 'Unlimited';
    }
    if (summary('selected')) summary('selected').textContent = selectedCount;
    const checked = [...root.querySelectorAll('input[name="selected_features"]:checked')];
    const selectedIds = new Set(checked.map(input => input.value));
    const effectiveIds = new Set([...commonIds, ...selectedIds]);
    if (summary('effective')) summary('effective').textContent = effectiveIds.size;
    if (summary('feature-names')) summary('feature-names').textContent = checked.length
      ? checked.map(input => input.closest('.feature-choice')?.querySelector('.feature-choice__top strong')?.textContent?.trim()).filter(Boolean).join(', ')
      : 'None selected';
    const missing = [];
    checked.forEach(input => {
      const choice = input.closest('.feature-choice');
      (choice?.dataset.featureDependencies || '').split(',').filter(Boolean).forEach(depId => {
        if (!selectedIds.has(depId) && !commonIds.has(depId)) {
          const depName = root.querySelector(`.feature-choice[data-feature-id="${depId}"] .feature-choice__top strong`)?.textContent?.trim() || 'a required feature';
          const featureName = choice?.querySelector('.feature-choice__top strong')?.textContent?.trim() || 'Selected feature';
          missing.push(`${featureName} requires ${depName}. Select it manually.`);
        }
      });
    });
    const uniqueWarnings = [...new Set(missing)];
    if (dependencyWarning) {
      dependencyWarning.hidden = uniqueWarnings.length === 0;
      dependencyWarning.textContent = uniqueWarnings.length ? `Dependency review: ${uniqueWarnings.join(' ')}` : '';
    }
  };
  let changed = false;
  if (form) {
    form.addEventListener('input', () => { changed = true; updateSummary(); });
    form.addEventListener('change', () => { changed = true; updateSummary(); });
    form.addEventListener('submit', () => { changed = false; });
    window.addEventListener('beforeunload', event => { if (changed) { event.preventDefault(); event.returnValue = ''; } });
  }
  updateSummary();
  updateCount();
})();

