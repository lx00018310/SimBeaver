/* CAD2Sim Light UI — Smooth-Scroll Section Anchor & Scroll-Spy Helper */
function initDeoddScrollNav(navSelector = '#navPills', sectionSelector = 'section.page-box') {
  const nav = document.querySelector(navSelector);
  const sections = [...document.querySelectorAll(sectionSelector)].filter(s => !s.hidden);
  if (!nav || !sections.length) return;

  nav.replaceChildren(...sections.map((s, i) => {
    const label = s.dataset.title || s.id || `板块 ${i + 1}`;
    const num = String(i + 1).padStart(2, '0');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'nav-pill' + (i === 0 ? ' active' : '');
    button.textContent = num + ' ' + label;
    return button;
  }));

  const btns = [...nav.querySelectorAll('.nav-pill')];
  const setActive = (idx) => btns.forEach((b, k) => b.classList.toggle('active', k === idx));

  btns.forEach((b, i) => {
    b.onclick = () => {
      sections[i].scrollIntoView({ behavior: 'smooth', block: 'start' });
      setActive(i);
    };
  });

  const obs = new IntersectionObserver((entries) => {
    const visible = entries
      .filter(e => e.isIntersecting)
      .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
    if (visible.length) {
      const idx = sections.indexOf(visible[0].target);
      if (idx >= 0) setActive(idx);
    }
  }, { rootMargin: '-15% 0px -60% 0px', threshold: [0.1, 0.35, 0.6] });

  sections.forEach(s => obs.observe(s));
}
