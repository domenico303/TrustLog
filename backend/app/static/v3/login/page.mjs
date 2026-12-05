import {login as demoLogin} from './demo.mjs';

// The original static kit explicitly supplies fixture/store. Integrated shells inject session.
export function login(view, ctx) {
  if (!ctx.session && ctx.fixture && ctx.store) return demoLogin(view, ctx);
  view.innerHTML = '<div class="login"><div class="cover"><div class="brand">TrustLog</div><h1>Console di audit</h1></div><form class="loginform"><h2>Accedi</h2><label>Utente<input name="login" autocomplete="username" required></label><label>Password<input name="password" type="password" autocomplete="current-password" required></label><button class="primary">Accedi</button><p role="alert"></p></form></div>';
  const form = view.querySelector('form');
  form.onsubmit = async event => {
    event.preventDefault();
    const button = form.querySelector('button');
    if (button.disabled) return;
    button.disabled = true;
    const alert = form.querySelector('[role=alert]');
    alert.textContent = '';
    try {
      await ctx.session.signIn(form.elements.login.value, form.elements.password.value);
      ctx.nav('dashboard');
    } catch (error) {
      alert.textContent = error instanceof TypeError ? 'Connessione non disponibile.' : error.message;
    } finally { button.disabled = false; }
  };
}

export function logout(button, session, showError) {
  button.onclick = async () => {
    button.disabled = true;
    try { await session.signOut(); }
    catch { showError('Uscita non riuscita. Riprova.'); }
    finally { button.disabled = false; }
  };
}
