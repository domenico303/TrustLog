export function login(view,ctx){
  view.innerHTML='<div class="login"><div class="cover"><div class="brand">TrustLog</div><h1>Console di audit</h1><p>SAPD · Gruppo 43</p></div><form class="loginform"><h2>Accedi</h2><p>Credenziali dimostrative precompilate</p><label>Utente<input name="user" value="demo-admin" required></label><label>Password demo<input name="pwd" type="password" value="trustlog-demo" required></label><button class="primary">Accedi alla console</button><small>demo-admin / trustlog-demo</small><p role="alert"></p></form></div>';
  view.querySelector('form').onsubmit=e=>{
    e.preventDefault();const f=new FormData(e.target);
    if(f.get('user')!=='demo-admin'||f.get('pwd')!=='trustlog-demo'){view.querySelector('[role=alert]').textContent='Credenziali demo errate';return;}
    ctx.store.setItem('demo-session','1');
    // La rotta richiesta potrebbe essere già dashboard dopo un accesso diretto.
    ctx.nav('dashboard');window.dispatchEvent(new Event('hashchange'));
  };
}
