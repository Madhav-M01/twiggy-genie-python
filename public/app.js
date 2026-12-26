const $ = id => document.getElementById(id);
const state = {
  token: sessionStorage.getItem('twiggy-token') ?? '', profile: null,
  conversation: sessionStorage.getItem('twiggy-chat') ?? crypto.randomUUID(),
  cart: { items: [] }, choices: [], working: false, accountMode: 'login', tracking: null,
  speak: localStorage.getItem('twiggy-voice') === 'true'
};
sessionStorage.setItem('twiggy-chat', state.conversation);
const rupees = value => '₹' + new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 }).format(value);
function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
async function request(path, options = {}) {
  const { method = 'GET', body, signal } = options;
  const headers = { ...(state.token && { authorization: 'Bearer ' + state.token }),
    ...(body && { 'content-type': 'application/json' }) };
  const response = await fetch(path, { method, body: body && JSON.stringify(body), headers, signal });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data.message ?? 'This request could not be completed.');
    error.status = response.status;
    throw error;
  }
  return response;
}
async function data(path, options) { return (await request(path, options)).json(); }
function notice(message = '') { $('status').textContent = message; }
function scroll() { $('scroll').scrollTop = $('scroll').scrollHeight; }
function setToken(token) {
  state.token = token;
  if (token) sessionStorage.setItem('twiggy-token', token);
  else sessionStorage.removeItem('twiggy-token');
  $('profile').textContent = token ? state.profile?.city ?? 'Profile' : 'Sign in';
  $('logout').hidden = !token;
}
function renderCart(cart) {
  state.cart = cart;
  const root = $('cart');
  root.replaceChildren();
  $('count').textContent = cart.items.reduce((total, item) => total + item.quantity, 0);
  $('review').disabled = !cart.items.length || state.working;
  if (!cart.items.length) { root.append(el('p', 'Your dishes will appear here as Genie adds them.', 'empty')); return; }
  for (const item of cart.items) {
    const line = el('div', undefined, 'cart-line');
    line.append(el('strong', item.quantity + ' × ' + item.name), el('span', item.restaurant_name + ' · ' + rupees(item.line_total)));
    root.append(line);
  }
  const total = el('div', undefined, 'total');
  total.append(el('span', 'Total'), el('span', rupees(cart.total)));
  root.append(total);
  if (cart.eta_minutes !== null) root.append(el('p', 'Estimated delivery: ' + cart.eta_minutes + ' min', 'warn'));
  if (cart.exceeds_default_budget) root.append(el('p', 'Above your ' + rupees(cart.default_budget) + ' default budget.', 'warn'));
}
async function consume(response, handle) {
  const decoder = new TextDecoder();
  let pending = '';
  for await (const bytes of response.body) {
    pending += decoder.decode(bytes, { stream: true });
    let boundary = pending.indexOf('\n\n');
    while (boundary >= 0) {
      const event = pending.slice(0, boundary);
      pending = pending.slice(boundary + 2);
      const eventType = event.match(/^event: (.+)$/m)?.[1];
      const payload = event.match(/^data: (.+)$/m)?.[1];
      if (eventType && payload) handle(eventType, JSON.parse(payload));
      boundary = pending.indexOf('\n\n');
    }
  }
}
function renderOrder(order) {
  $('tracking').hidden = false;
  const node = $('order');
  const label = status => status[0] + status.slice(1).toLowerCase().replaceAll('_', ' ');
  const history = el('ol');
  const time = new Intl.DateTimeFormat('en-IN', { hour: 'numeric', minute: '2-digit' });
  for (const entry of order.history) history.append(el('li', label(entry.status) + ' · ' + time.format(new Date(entry.at))));
  node.replaceChildren(el('p', label(order.status) + ' · ' + rupees(order.total)), history);
  if (['PLACED', 'ACCEPTED'].includes(order.status)) {
    const button = el('button', 'Cancel this order', 'ghost');
    button.addEventListener('click', () => send('Cancel order ' + order.order_id));
    node.append(button);
  }
}
function followOrder(order) {
  renderOrder(order);
  state.tracking?.abort();
  if (['DELIVERED', 'CANCELLED'].includes(order.status)) return;
  const controller = new AbortController();
  state.tracking = controller;
  request('/api/orders/' + order.order_id + '/events', { signal: controller.signal })
    .then(response => consume(response, (event, snapshot) => {
      if (event !== 'order') return;
      renderOrder(snapshot);
      if (snapshot.status !== order.status) {
        $('messages').append(el('p', 'Delivery update · ' + snapshot.status.toLowerCase().replaceAll('_', ' '), 'trace'));
        scroll();
      }
    }))
    .catch(error => { if (error.name !== 'AbortError') notice('Delivery updates are disconnected. Ask Genie to track your order.'); });
}
function offer(options) {
  document.querySelector('.choices')?.remove();
  if (!options.length) return;
  const root = el('div', undefined, 'choices');
  for (const option of options) {
    const button = el('button', option);
    button.type = 'button';
    button.addEventListener('click', () => send(option));
    root.append(button);
  }
  $('messages').append(root);
}
async function send(text) {
  const message = text.trim();
  if (!message || state.working) return;
  if (!state.token) {
    $('message').value = message;
    openAccount('login');
    return;
  }
  state.working = true;
  $('send').disabled = true;
  $('review').disabled = true;
  $('message').value = '';
  $('welcome').hidden = true;
  offer([]);
  notice('Genie is working…');
  const conversation = $('messages');
  const user = el('p', message, 'bubble user');
  const trace = el('details', undefined, 'trace');
  const traceList = el('ol');
  trace.append(el('summary', 'Tool activity'), traceList);
  trace.hidden = true;
  const reply = el('p', undefined, 'bubble assistant');
  reply.hidden = true;
  conversation.append(user, trace, reply);
  scroll();
  try {
    const response = await request('/api/chat', { method: 'POST', body: { message, conversation_id: state.conversation } });
    await consume(response, (event, payload) => {
      if (event === 'tool') {
        trace.hidden = false;
        const last = traceList.lastElementChild;
        const result = payload.status === 'done' ? (payload.count === undefined ? 'Done' : payload.count + ' found')
          : payload.status === 'error' ? 'Needs attention' : 'Running…';
        const wording = payload.label + ' · ' + result;
        if (payload.status === 'running' || !last) traceList.append(el('li', wording));
        else last.textContent = wording;
      }
      if (event === 'delta') { reply.hidden = false; reply.textContent += payload.text; }
      if (event === 'cart') renderCart(payload);
      if (event === 'order') followOrder(payload);
      if (event === 'done') {
        reply.hidden = false;
        reply.textContent = payload.reply;
        offer(payload.choices);
        if (state.speak && 'speechSynthesis' in window) {
          const speech = new SpeechSynthesisUtterance(payload.reply);
          speech.lang = 'en-IN';
          window.speechSynthesis.speak(speech);
        }
      }
      if (event === 'error') throw new Error(payload.message);
      scroll();
    });
    notice('');
  } catch (error) {
    reply.hidden = false;
    reply.textContent = error.message;
    notice('');
    if (error.status === 401) { setToken(''); openAccount('login'); }
  } finally {
    state.working = false;
    $('send').disabled = false;
    $('review').disabled = !state.cart.items.length;
  }
}
function openAccount(mode) {
  state.accountMode = mode;
  const profile = mode === 'profile';
  const signup = mode === 'signup';
  $('account-title').textContent = profile ? 'Delivery preferences' : signup ? 'Create your account' : 'Sign in';
  $('account-submit').textContent = profile ? 'Save preferences' : signup ? 'Create account' : 'Sign in';
  $('switch').textContent = signup ? 'Already have an account? Sign in' : 'Create an account';
  $('switch').hidden = profile;
  $('preferences').hidden = !profile && !signup;
  $('speech-label').hidden = !profile || !('speechSynthesis' in window);
  $('speech').checked = state.speak;
  $('account-error').textContent = '';
  $('password').autocomplete = signup ? 'new-password' : 'current-password';
  $('email').required = $('password').required = !profile;
  $('address').required = $('city').required = $('budget').required = profile || signup;
  for (const label of document.querySelectorAll('[data-auth]')) label.hidden = profile;
  if (profile && state.profile) {
    for (const field of ['city', 'address', 'diet', 'budget']) $(field).value = state.profile[field];
    $('allergens').value = state.profile.allergens.join(', ');
  }
  if (!$('account').open) $('account').showModal();
}
async function refresh() {
  if (!state.token) { setToken(''); renderCart({ items: [] }); return; }
  try {
    const [account, cart] = await Promise.all([data('/api/profile'), data('/api/cart')]);
    state.profile = account.profile;
    setToken(state.token);
    renderCart(cart);
  } catch (error) {
    if (error.status === 401) setToken('');
    notice(error.message);
  }
}
$('chat').addEventListener('submit', event => { event.preventDefault(); send($('message').value); });
$('message').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send(event.target.value); }
});
$('review').addEventListener('click', () => send('Review my cart'));
$('profile').addEventListener('click', () => openAccount(state.token ? 'profile' : 'login'));
$('close-dialog').addEventListener('click', () => $('account').close());
$('switch').addEventListener('click', () => openAccount(state.accountMode === 'signup' ? 'login' : 'signup'));
$('logout').addEventListener('click', async () => {
  try { await request('/api/auth/logout', { method: 'POST' }); }
  catch (error) { if (error.status !== 401) { notice(error.message); return; } }
  state.tracking?.abort();
  state.profile = null;
  setToken('');
  $('messages').replaceChildren();
  $('tracking').hidden = true;
  $('welcome').hidden = false;
  state.conversation = crypto.randomUUID();
  sessionStorage.setItem('twiggy-chat', state.conversation);
  renderCart({ items: [] });
});
$('account-form').addEventListener('submit', async event => {
  event.preventDefault();
  $('account-submit').disabled = true;
  $('account-error').textContent = '';
  const { accountMode } = state;
  try {
    const profile = {
      city: $('city').value, address: $('address').value, diet: $('diet').value,
      budget: Number($('budget').value), allergens: $('allergens').value.split(',').map(value => value.trim()).filter(Boolean)
    };
    if (accountMode === 'profile') {
      await data('/api/profile', { method: 'PATCH', body: profile });
      state.speak = $('speech').checked;
      localStorage.setItem('twiggy-voice', String(state.speak));
    } else {
      const result = await data('/api/auth/' + accountMode, { method: 'POST', body: {
        email: $('email').value, password: $('password').value, ...(accountMode === 'signup' && { profile })
      } });
      state.profile = result.profile;
      setToken(result.token);
      $('password').value = '';
    }
    $('account').close();
    await refresh();
    $('message').focus();
  } catch (error) { $('account-error').textContent = error.message; }
  finally { $('account-submit').disabled = false; }
});
for (const button of document.querySelectorAll('[data-prompt]')) button.addEventListener('click', () => send(button.dataset.prompt));
const SpeechRecognition = window.SpeechRecognition ?? window.webkitSpeechRecognition;
if (SpeechRecognition) {
  const microphone = $('mic');
  microphone.hidden = false;
  microphone.setAttribute('aria-pressed', 'false');
  const speech = new SpeechRecognition();
  speech.lang = 'en-IN';
  speech.onstart = () => { microphone.setAttribute('aria-pressed', 'true'); notice('Listening…'); };
  speech.onend = () => microphone.setAttribute('aria-pressed', 'false');
  speech.onerror = () => notice('Voice input couldn’t start. Check microphone access or type your message.');
  speech.onresult = event => {
    $('message').value = event.results[0][0].transcript;
    $('message').focus();
    notice('Review your transcription, then send it.');
  };
  microphone.addEventListener('click', () => {
    if (microphone.getAttribute('aria-pressed') === 'true') speech.stop();
    else { try { speech.start(); } catch { notice('Voice input is already running.'); } }
  });
}
data('/api/cities').then(result => {
  for (const city of result.cities) {
    const option = el('option', city);
    option.value = city;
    $('city').append(option);
  }
}).catch(error => notice(error.message));
refresh();
