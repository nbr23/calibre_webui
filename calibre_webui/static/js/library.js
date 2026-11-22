const menuButton = document.querySelector('.menu-toggle');
const menu = document.getElementById('navigation-menu');

function setMenuOpen(open) {
  menuButton.setAttribute('aria-expanded', String(open));
  menu.classList.toggle('is-open', open);
}

menuButton.addEventListener('click', () => {
  setMenuOpen(menuButton.getAttribute('aria-expanded') !== 'true');
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && menuButton.getAttribute('aria-expanded') === 'true') {
    setMenuOpen(false);
    menuButton.focus();
  }
});

document.querySelectorAll('.upload-control input').forEach(input => {
  input.addEventListener('change', () => {
    if (input.files.length) input.form.requestSubmit();
  });
});

const navigation = document.querySelector('.navigation-links');
let previousRunning = 0;

async function pollTaskCounts() {
  try {
    const response = await fetch(navigation.dataset.countUrl);
    if (!response.ok) return;
    const counts = await response.json();
    for (const badge of navigation.querySelectorAll('[data-status]')) {
      const count = counts[badge.dataset.status.toUpperCase()];
      badge.textContent = count || '';
    }
    if (previousRunning > 0 && counts.RUNNING === 0) {
      document.dispatchEvent(new Event('tasks-finished'));
    }
    previousRunning = counts.RUNNING;
  } catch (error) {
    console.error('Could not load task counts', error);
  } finally {
    window.setTimeout(pollTaskCounts, 5000);
  }
}

pollTaskCounts();
