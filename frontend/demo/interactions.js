const root = document.documentElement;
const prompt = document.querySelector('#prompt');
const composer = document.querySelector('#composer');
const send = composer.querySelector('.send');
const toast = document.querySelector('.toast');
const toastText = document.querySelector('#toast-text');
let toastTimer;

function showToast(message) {
  toastText.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 2600);
}

document.addEventListener('pointermove', event => {
  root.style.setProperty('--mx', `${event.clientX}px`);
  root.style.setProperty('--my', `${event.clientY}px`);
}, { passive: true });

document.querySelectorAll('.nav-item').forEach(item => {
  item.addEventListener('click', () => {
    document.querySelectorAll('.nav-item').forEach(nav => {
      nav.classList.remove('active');
      nav.removeAttribute('aria-current');
    });
    item.classList.add('active');
    item.setAttribute('aria-current', 'page');
    const label = item.querySelector('span').textContent;
    showToast(`${label}为交互概念展示`);
  });
});

document.querySelectorAll('.step').forEach(step => {
  step.addEventListener('click', () => {
    const expanded = step.classList.toggle('expanded');
    step.setAttribute('aria-expanded', String(expanded));
  });
});

document.querySelectorAll('[data-toast]').forEach(button => {
  button.addEventListener('click', () => showToast(button.dataset.toast));
});

prompt.addEventListener('input', () => {
  send.disabled = !prompt.value.trim();
  prompt.style.height = 'auto';
  prompt.style.height = `${Math.min(prompt.scrollHeight, 130)}px`;
});

prompt.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (prompt.value.trim()) composer.requestSubmit();
  }
});

composer.addEventListener('submit', event => {
  event.preventDefault();
  if (!prompt.value.trim()) return;
  showToast('Demo：消息已进入 Agent 队列');
  prompt.value = '';
  prompt.style.height = 'auto';
  send.disabled = true;
});

document.querySelector('[data-copy]').addEventListener('click', async () => {
  const text = document.querySelector('.agent-answer').innerText;
  try {
    await navigator.clipboard.writeText(text);
    showToast('回答已复制');
  } catch {
    showToast('当前环境不支持剪贴板');
  }
});
