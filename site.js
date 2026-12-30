// operable drill plate: tab switching between records / grants / audit panes
(function () {
  const tabs = document.querySelectorAll('.tab[data-pane]');
  tabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      tabs.forEach((t) => t.setAttribute('aria-selected', 'false'));
      tab.setAttribute('aria-selected', 'true');
      document.querySelectorAll('.pane').forEach((p) => { p.hidden = p.id !== tab.dataset.pane; });
    });
    tab.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      const list = [...tabs];
      const i = list.indexOf(tab);
      const next = list[(i + (e.key === 'ArrowRight' ? 1 : -1) + list.length) % list.length];
      next.focus(); next.click();
    });
  });
})();
