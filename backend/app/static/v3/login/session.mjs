// The V2 server is authoritative. Session and CSRF cookies stay HttpOnly.
export function createSession({request = fetch, expired = () => {}} = {}) {
  let csrf = null;
  const send = (path, options = {}) => request(path, {
    credentials: 'same-origin', cache: 'no-store', ...options,
  });

  async function current() {
    const response = await send('/api/v2/admin/session');
    if (response.status === 401) { csrf = null; return null; }
    if (!response.ok) throw Error('Servizio sessioni non disponibile.');
    const data = await response.json();
    if (!data.login || !data.csrf_token) throw Error('Risposta di sessione incompleta.');
    csrf = data.csrf_token;
    return data.login;
  }

  async function signIn(login, password) {
    const form = await send('/login');
    if (!form.ok) throw Error('Servizio di accesso non disponibile.');
    const html = new DOMParser().parseFromString(await form.text(), 'text/html');
    const token = html.querySelector('form[action="/auth/login"] input[name="csrf"]')?.value;
    if (!token) {
      if (form.redirected && await current()) return;
      throw Error('Ricarica il modulo di accesso.');
    }
    const result = await send('/auth/login', {method:'POST', redirect:'manual',
      body:new URLSearchParams({login, password, csrf:token})});
    if (result.status === 401) throw Error('Credenziali non valide.');
    if (result.status === 429) throw Error('Troppi tentativi. Riprova più tardi.');
    if (result.status === 403) throw Error('Modulo scaduto. Riprova.');
    if (result.type !== 'opaqueredirect' && result.status !== 303)
      throw Error('Servizio di accesso non disponibile.');
    if (!await current()) throw Error('Sessione non disponibile.');
  }

  async function signOut() {
    if (!await current()) { expired(); return; }
    const res = await send('/auth/logout', {method:'POST', redirect:'manual',
      body:new URLSearchParams({csrf})});
    if ((res.type !== 'opaqueredirect' && res.status !== 303) || await current())
      throw Error('Uscita non riuscita. Riprova.');
    csrf = null;
    expired();
  }

  async function api(path, {method = 'GET', body, signal} = {}) {
    const url = new URL(path, location.origin);
    if (url.origin !== location.origin) throw Error('Origine API non valida.');
    const headers = {};
    if (!['GET', 'HEAD'].includes(method.toUpperCase())) {
      if (!await current()) { expired(); return {status:401, data:null}; }
      headers['X-CSRF-Token'] = csrf;
      if (body !== undefined) headers['Content-Type'] = 'application/json';
    }
    const res = await send(url, {method, headers, signal, body:JSON.stringify(body)});
    if (res.status === 401) { csrf = null; expired(); }
    return {status:res.status, data:res.status === 204 ? null : await res.json()};
  }
  return {current, signIn, signOut, api};
}
