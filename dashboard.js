(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const tg = window.Telegram?.WebApp;
  const api = (window.SYNCVIEW_SERVER_URL || location.origin).replace(/\/$/, '');
  const auth = () => ({'Content-Type':'application/json','X-Telegram-Init-Data':tg?.initData || ''});
  let profile = null, rooms = [], selectedRoom = null, globalChatSocket = null, roomChatSocket = null, globalChatSeen = new Set();
  const escapeHtml = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function request(path, options={}) {
    const response = await fetch(api + path, {...options, headers:{...auth(), ...(options.headers||{})}});
    const data = await response.json().catch(()=>({}));
    if (!response.ok) throw new Error(data.detail || `Ошибка ${response.status}`);
    return data;
  }
  function toast(message) {
    const el=$('toast');
    if (!el) return;
    el.textContent=message; el.classList.add('show');
    clearTimeout(toast.timer); toast.timer=setTimeout(()=>el.classList.remove('show'),3000);
  }
  const seasonMeta={winter:{icon:'❄️',particles:['❄','✦','❅','❄']},spring:{icon:'🌸',particles:['🌸','🌼','✿','🦋']},summer:{icon:'☀️',particles:['☀','✦','🌺','✨']},autumn:{icon:'🍁',particles:['🍂','🍁','✦','🍃']}};
  function renderSeasonFx(theme) {
    const root=$('seasonFx'); if(!root)return; root.innerHTML='';
    if(localStorage.getItem('syncview_motion')==='off'||window.matchMedia('(prefers-reduced-motion: reduce)').matches){document.body.classList.add('season-motion-off');return;}
    document.body.classList.remove('season-motion-off'); const symbols=seasonMeta[theme]?.particles||seasonMeta.winter.particles;
    for(let i=0;i<18;i++){const el=document.createElement('span');el.className='season-particle';el.textContent=symbols[i%symbols.length];el.style.setProperty('--x',`${(i*47+11)%100}%`);el.style.setProperty('--size',`${12+(i*7)%15}px`);el.style.setProperty('--alpha',`${.18+((i*13)%35)/100}`);el.style.setProperty('--duration',`${13+(i*5)%17}s`);el.style.setProperty('--delay',`${-((i*3)%22)}s`);el.style.setProperty('--drift',`${((i*19)%90)-45}px`);root.append(el);}
  }
  function applySeason(theme) {
    const allowed=['winter','spring','summer','autumn'];
    const season=allowed.includes(theme)?theme:'winter';
    document.body.dataset.season=season; localStorage.setItem('syncview_season',season); renderSeasonFx(season); const roomIcon=$('roomSeasonIcon'); if(roomIcon)roomIcon.textContent=seasonMeta[season].icon;
    const select=$('dashTheme'); if(select) select.value=season;
    document.querySelectorAll('[data-dash-season]').forEach(b=>b.classList.toggle('active',b.dataset.dashSeason===season));
    return season;
  }
  function page(name) {
    if(name!=='chat' && roomChatSocket){try{roomChatSocket.close()}catch(_){} roomChatSocket=null;}
    document.body.classList.add('dashboard-mode'); document.body.classList.remove('room-mode');
    document.querySelectorAll('.dash-page').forEach(x=>x.classList.toggle('active',x.dataset.dashPage===name));
    document.querySelectorAll('.dash-tab').forEach(x=>x.classList.toggle('active',x.dataset.tab===name));
  }
  function openRoom(room) {
    document.body.classList.remove('dashboard-mode'); document.body.classList.add('room-mode');
    window.dispatchEvent(new CustomEvent('syncview:open-room',{detail:room}));
  }
  async function loadProfile() {
    profile=await request('/api/me');
    const name=profile.display_name || [profile.first_name,profile.last_name].filter(Boolean).join(' ') || 'Пользователь';
    $('dashGreeting').textContent=`Привет, ${name}!`;
    $('dashAvatar').textContent=(name[0]||'Я').toUpperCase();
    if(profile.photo_url && /^https:\/\//.test(profile.photo_url)) $('dashAvatar').innerHTML=`<img src="${escapeHtml(profile.photo_url)}" alt="Аватар" style="width:100%;height:100%;object-fit:cover;border-radius:inherit">`;
    $('dashSubStatus').textContent=profile.subscription ? `Подписка: ${profile.subscription.plan}${profile.subscription.ends_at ? ' до '+new Date(profile.subscription.ends_at).toLocaleDateString() : ' · навсегда'}` : 'Бесплатный профиль';
    if($('dashHeroStatus')) $('dashHeroStatus').textContent=profile.subscription?'👑 Подписка активна':'⛔ Нет подписки';
    $('dashProfile').innerHTML=`<div><b>${escapeHtml(name)}</b></div><div class="dash-muted">@${escapeHtml(profile.username||'не указан')} · Telegram ID: ${profile.id}</div><div class="dash-muted">Посещено комнат: ${profile.rooms_count}</div>`;
    $('dashDisplayName').value=profile.display_name||name;
    const link=`https://t.me/${window.SYNCVIEW_BOT_USERNAME}?start=ref_${profile.referral_code}`;
    $('dashReferral').innerHTML=`${escapeHtml(link)} <button class="dash-btn" id="copyReferral">Копировать</button><div class="dash-muted">Приглашено: ${profile.referrals||0} · Первых покупок: ${profile.referral_purchases||0}</div>`;
    $('copyReferral')?.addEventListener('click',()=>navigator.clipboard?.writeText(link).then(()=>toast('Ссылка скопирована')).catch(()=>toast(link)));
    try {
      const payments=await request('/api/me/payments');
      $('dashPayments').innerHTML=payments.payments.map(p=>`<div class="dash-room">${escapeHtml(p.plan)} · ${p.amount} ⭐ <small>${new Date(p.created_at).toLocaleDateString()}</small></div>`).join('') || 'Платежей пока нет.';
    } catch (_) { $('dashPayments').textContent='История платежей недоступна.'; }
  }
  async function loadRooms() {
    const data=await request('/api/rooms'); rooms=data.rooms||[];
    const html=rooms.length ? rooms.map(r=>{const closed=r.status==='closed';const status=closed?'🔒 Закрыта':r.status==='active'?'🟢 Активная':'🕓 Ожидает';return `<article class="dash-room room-cartoon-card"><div class="room-card-art">${closed?'🔒':'🎬'}</div><div class="room-card-info"><b>${escapeHtml(r.name)}</b><div class="room-card-meta"><span class="room-meta-chip">🔑 ${escapeHtml(r.code)}</span><span class="room-meta-chip">👥 ${r.participants}</span><span class="room-meta-chip">${status}</span></div></div><div class="room-card-actions"><button class="dash-btn" data-enter="${r.id}" ${closed?'disabled':''}>${closed?'Недоступна':'▶ Войти'}</button>${r.is_owner&&!closed?`<button class="dash-btn" data-invite="${r.id}">📨 Пригласить</button><button class="dash-btn" data-close="${r.id}">🔒 Закрыть</button>`:''}</div></article>`}).join('') : '<div class="dash-muted">Комнат пока нет. Создайте первую!</div>';
    $('dashRooms').innerHTML=html; $('dashRecent').innerHTML=html;
    $('dashChatRooms').hidden=false; $('dashChatPanel').hidden=true;
    $('dashChatRooms').innerHTML=rooms.map(r=>`<div class="dash-room"><b>${escapeHtml(r.name)}</b><button class="dash-btn" data-chat="${r.id}">Открыть чат</button></div>`).join('') || '<div class="dash-muted">Нет комнат с доступным чатом.</div>';
    document.querySelectorAll('[data-enter]').forEach(b=>b.onclick=()=>openRoom({id:b.dataset.enter}));
    document.querySelectorAll('[data-invite]').forEach(b=>b.onclick=async()=>{try{const d=await request(`/api/rooms/${b.dataset.invite}/invite`);if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(d.url);toast('Приглашение скопировано')}else toast(d.url)}catch(e){toast(e.message)}});
    document.querySelectorAll('[data-close]').forEach(b=>b.onclick=async()=>{if(!confirm('Закрыть комнату? История сохранится, вход будет запрещён.'))return;try{await request(`/api/rooms/${b.dataset.close}/close`,{method:'POST'});toast('Комната закрыта');await loadRooms()}catch(e){toast(e.message)}});
    document.querySelectorAll('[data-chat]').forEach(b=>b.onclick=()=>{selectedRoom=b.dataset.chat;page('chat');connectRoomChat(selectedRoom);loadChat()});
  }
  function renderGlobalChat(messages, replace=false) {
    const box=$('globalChatMessages'); if(!box)return;
    const nearBottom=(box.scrollHeight-box.scrollTop-box.clientHeight)<72;
    if(replace){box.innerHTML='';globalChatSeen.clear();}
    for(const m of messages||[]) {
      if(!m?.id || globalChatSeen.has(m.id)) continue;
      globalChatSeen.add(m.id);
      const row=document.createElement('div'); row.className='dash-room';
      const content=document.createElement('div'); content.style.width='100%';
      const author=document.createElement('b'); author.textContent=m.author||'Пользователь';
      const body=document.createElement('div'); body.textContent=m.body||''; body.style.whiteSpace='pre-wrap';
      const time=document.createElement('small'); time.className='dash-muted'; time.textContent=new Date(m.created_at).toLocaleString();
      content.append(author,body,time); row.append(content); box.append(row);
    }
    if(nearBottom) box.scrollTop=box.scrollHeight;
  }
  async function loadGlobalChat() {
    try { const data=await request('/api/chat/messages?limit=50'); renderGlobalChat(data.messages,true); $('globalChatStatus').textContent='История загружена'; }
    catch(e){ $('globalChatStatus').textContent='Чат временно недоступен: '+e.message; }
  }
  async function sendGlobalChat() {
    const input=$('globalChatInput'), body=input.value.trim(); if(!body)return;
    input.disabled=true;
    try { const message=await request('/api/chat/messages',{method:'POST',body:JSON.stringify({body})}); renderGlobalChat([message]); input.value=''; }
    catch(e){toast(e.message)} finally {input.disabled=false;input.focus();}
  }
  function connectGlobalChat() {
    if(!tg?.initData || globalChatSocket && [WebSocket.OPEN,WebSocket.CONNECTING].includes(globalChatSocket.readyState))return;
    try {
      const wsUrl=api.replace(/^http:/,'ws:').replace(/^https:/,'wss:')+'/ws/chat';
      globalChatSocket=new WebSocket(wsUrl);
      globalChatSocket.onopen=()=>{globalChatSocket.send(JSON.stringify({init_data:tg.initData}));$('globalChatStatus').textContent='Онлайн · WebSocket';};
      globalChatSocket.onmessage=e=>{try{const msg=JSON.parse(e.data);if(msg.type==='history')renderGlobalChat(msg.messages,true);else if(msg.type==='chat_message')renderGlobalChat([msg.message]);}catch(_){}};
      globalChatSocket.onclose=()=>{$('globalChatStatus').textContent='Переподключение…';globalChatSocket=null;setTimeout(connectGlobalChat,5000);};
      globalChatSocket.onerror=()=>{$('globalChatStatus').textContent='Нет WebSocket · работает резервное обновление';};
    } catch(_){$('globalChatStatus').textContent='Работает резервное обновление';}
  }
  function connectRoomChat(roomId) {
    if (roomChatSocket) { try { roomChatSocket.close(); } catch (_) {} roomChatSocket=null; }
    if (!tg?.initData || !roomId) return;
    try {
      const base=api.replace(/^http:/,'ws:').replace(/^https:/,'wss:');
      const ws=new WebSocket(`${base}/ws/rooms/${encodeURIComponent(roomId)}?initData=${encodeURIComponent(tg.initData)}`);
      roomChatSocket=ws;
      ws.onmessage=event=>{
        try {
          const msg=JSON.parse(event.data);
          if (msg.type==='chat_message' && selectedRoom===roomId) loadChat();
          if (msg.type==='member_joined' && selectedRoom===roomId) toast(`${msg.user?.name || 'Новый участник'} вошёл в комнату`);
          if (msg.type==='room_closed') { toast('Комната закрыта владельцем'); page('rooms'); loadRooms(); }
        } catch (_) {}
      };
      ws.onclose=()=>{ if(roomChatSocket===ws) roomChatSocket=null; };
    } catch (_) { roomChatSocket=null; }
  }
  async function loadChat() {
    if(!selectedRoom)return;
    try {
      const data=await request(`/api/rooms/${selectedRoom}/chat`);
      $('dashChatRooms').hidden=true; $('dashChatPanel').hidden=false;
      const box=$('dashChatMessages'); const stickToBottom=(box.scrollHeight-box.scrollTop-box.clientHeight)<64;
      box.innerHTML=data.messages.map(m=>`<div class="dash-room"><div><b>${escapeHtml(m.author)}</b><div>${escapeHtml(m.body)}</div><small class="dash-muted">${new Date(m.created_at).toLocaleString()}</small></div></div>`).join('') || '<div class="dash-muted">Сообщений пока нет.</div>';
      if(stickToBottom) box.scrollTop=box.scrollHeight;
    } catch(e) { toast(e.message); }
  }
  async function sendChat() {
    const body=$('dashChatInput').value.trim(); if(!body||!selectedRoom)return;
    try { await request(`/api/rooms/${selectedRoom}/messages`,{method:'POST',body:JSON.stringify({body})}); $('dashChatInput').value=''; await loadChat(); }
    catch(e) { toast(e.message); }
  }
  async function createRoom() {
    try {
      const name=$('newRoomName').value.trim()||'Комната SyncView'; const access=$('newRoomAccess').value; const password=$('newRoomPassword').value;
      const room=await request('/api/rooms',{method:'POST',body:JSON.stringify({name,access,password:access==='password'?password:null})});
      toast('Комната создана'); await loadRooms(); openRoom({id:room.id});
    } catch(e) { toast(e.message); }
  }
  async function joinRoom() {
    try {
      const room=await request('/api/rooms/join',{method:'POST',body:JSON.stringify({code:$('joinRoomCode').value.trim(),password:$('joinRoomPassword').value||null})});
      toast('Вы вошли в комнату'); await loadRooms(); openRoom({id:room.id});
    } catch(e) { toast(e.message); }
  }
  async function loadPlans() {
    const data=await request('/api/subscriptions/plans');
    $('dashPlans').innerHTML=data.plans.map(p=>`<div class="dash-plan"><span>${p.id==='7d'?'7 дней':p.id==='30d'?'30 дней':'Навсегда'}</span><b>${p.stars} ⭐</b><button class="dash-btn" data-buy="${p.id}">Купить</button></div>`).join('');
    document.querySelectorAll('[data-buy]').forEach(b=>b.onclick=async()=>{try{const invoice=await request('/api/subscriptions/invoice',{method:'POST',body:JSON.stringify({plan:b.dataset.buy})});if(tg?.openInvoice)tg.openInvoice(invoice.url);else location.href=invoice.url}catch(e){toast(e.message)}});
  }
  async function loadAdmin() {
    try {
      const stats=await request('/api/admin/overview'); $('dashAdmin').hidden=false;
      $('dashAdminStats').textContent=`Пользователи: ${stats.users} · Активные комнаты: ${stats.rooms} · Платежи: ${stats.payments} · Подписки: ${stats.subscriptions}`;
      const admins=await request('/api/admin/admins'); $('adminExtra').textContent=`Администраторов: ${admins.admins.length}`; const owner=Number(profile.id)===8642254406; ['setGlobalTheme','showAdminPayments','showAdminList'].forEach(id=>{if($(id))$(id).hidden=!owner}); if(!owner){['setGlobalTheme','showAdminPayments','showAdminList','showAdminRooms','showAdminLogs'].forEach(id=>$(id).hidden=true);$('globalTheme').hidden=true;}
      $('setGlobalTheme').onclick=async()=>{try{const x=await request('/api/admin/theme',{method:'POST',body:JSON.stringify({theme:$('globalTheme').value})});applySeason(x.theme);toast('Глобальная тема применена')}catch(e){toast(e.message)}};
      $('showAdminPayments').onclick=async()=>{try{const x=await request('/api/admin/payments');$('adminExtra').innerHTML=x.payments.map(p=>`<div class="dash-room">${p.user_id} · ${escapeHtml(p.plan)} · ${p.amount} ⭐</div>`).join('')||'Платежей нет'}catch(e){toast(e.message)}};
      $('showAdminList').onclick=async()=>{try{const x=await request('/api/admin/admins');$('adminExtra').innerHTML=x.admins.map(a=>`<div class="dash-room">${a.user_id} · ${escapeHtml(a.role)} ${Number(a.user_id)!==Number(profile.id)?`<button class="dash-btn" data-remove-admin="${a.user_id}">Снять</button>`:''}</div>`).join('');document.querySelectorAll('[data-remove-admin]').forEach(b=>b.onclick=async()=>{try{await request('/api/admin/admins/'+b.dataset.removeAdmin,{method:'DELETE'});toast('Роль снята');$('showAdminList').click()}catch(e){toast(e.message)}})}catch(e){toast(e.message)}};
      $('showAdminRooms').onclick=async()=>{try{const x=await request('/api/admin/rooms');$('adminExtra').innerHTML=x.rooms.map(r=>`<div class="dash-room">${escapeHtml(r.name)} · ${escapeHtml(r.status)} · ${r.participants} участн. ${r.status!=='closed'?`<button class="dash-btn" data-admin-close="${r.id}">Закрыть</button>`:''}</div>`).join('');document.querySelectorAll('[data-admin-close]').forEach(b=>b.onclick=async()=>{try{await request('/api/admin/rooms/'+b.dataset.adminClose+'/close',{method:'POST'});toast('Комната закрыта');$('showAdminRooms').click()}catch(e){toast(e.message)}})}catch(e){toast(e.message)}};
      $('showAdminLogs').onclick=async()=>{try{const x=await request('/api/admin/logs');$('adminExtra').innerHTML=x.logs.map(l=>`<div class="dash-room">${escapeHtml(l.action)} · ${escapeHtml(l.target_id)}<small>${new Date(l.created_at).toLocaleString()}</small></div>`).join('')||'Записей нет'}catch(e){toast(e.message)}};
    } catch (_) { /* not an admin */ }
  }
  async function searchAdminUser() {
    try {
      const data=await request('/api/admin/users?q='+encodeURIComponent($('adminSearch').value));
      $('adminResults').innerHTML=data.users.map(u=>`<div class="dash-room">${escapeHtml(u.name)} · ${u.id}<div><button class="dash-btn" data-grant="${u.id}">30 дней</button>${Number(profile?.id)===8642254406?`<button class="dash-btn" data-admin="${u.id}">Назначить админом</button>`:''}<button class="dash-btn" data-revoke="${u.id}">Отозвать</button></div></div>`).join('')||'Пользователь не найден.';
      document.querySelectorAll('[data-grant]').forEach(b=>b.onclick=async()=>{try{await request('/api/admin/subscriptions',{method:'POST',body:JSON.stringify({user_id:Number(b.dataset.grant),plan:'30d'})});toast('Подписка выдана')}catch(e){toast(e.message)}});
      document.querySelectorAll('[data-admin]').forEach(b=>b.onclick=async()=>{try{await request('/api/admin/admins/'+b.dataset.admin,{method:'POST'});toast('Администратор назначен')}catch(e){toast(e.message)}});
      document.querySelectorAll('[data-revoke]').forEach(b=>b.onclick=async()=>{try{await request('/api/admin/subscriptions/'+b.dataset.revoke,{method:'DELETE'});toast('Доступ отозван')}catch(e){toast(e.message)}});
    } catch(e) { toast(e.message); }
  }
  function bindWaterRipples() {
    document.addEventListener('pointerdown', event => {
      const target = event.target.closest('button,a,[role="button"],.dash-card,.room-cartoon-card');
      if (!target || target.disabled || target.closest('.season-fx')) return;
      const rect = target.getBoundingClientRect();
      const wave = document.createElement('span');
      wave.className = 'sv-ripple-wave';
      wave.style.setProperty('--ripple-x', `${event.clientX - rect.left}px`);
      wave.style.setProperty('--ripple-y', `${event.clientY - rect.top}px`);
      target.classList.add('sv-ripple-host');
      target.appendChild(wave);
      wave.addEventListener('animationend', () => wave.remove(), {once:true});
      window.setTimeout(() => wave.remove(), 1000);
    }, {passive:true});
  }
  async function init() {
    bindWaterRipples();
    document.body.classList.add('dashboard-mode');
    document.querySelectorAll('[data-tab]').forEach(b=>b.addEventListener('click',()=>page(b.dataset.tab)));
    $('dashCreate').onclick=()=>page('rooms'); $('dashJoinOpen').onclick=()=>page('rooms');
    $('createRoomBtn').onclick=createRoom; $('joinRoomBtn').onclick=joinRoom;
    $('saveDashName').onclick=async()=>{try{await request('/api/me',{method:'PATCH',body:JSON.stringify({display_name:$('dashDisplayName').value.trim()})});toast('Имя сохранено');await loadProfile()}catch(e){toast(e.message)}};
    const motionToggle=$('seasonMotionToggle'); if(motionToggle){motionToggle.checked=localStorage.getItem('syncview_motion')!=='off';motionToggle.addEventListener('change',()=>{localStorage.setItem('syncview_motion',motionToggle.checked?'on':'off');renderSeasonFx(document.body.dataset.season||'winter')})}
    $('saveTheme').onclick=async()=>{try{const x=await request('/api/settings/theme',{method:'POST',body:JSON.stringify({theme:$('dashTheme').value})});applySeason(x.theme);toast('Сезонное оформление сохранено')}catch(e){toast(e.message)}};
    document.querySelectorAll('[data-dash-season]').forEach(b=>b.addEventListener('click',()=>{applySeason(b.dataset.dashSeason);$('dashTheme').value=b.dataset.dashSeason;}));
    $('roomHomeBtn')?.addEventListener('click',()=>{document.body.classList.remove('room-mode');document.body.classList.add('dashboard-mode');page('rooms')});
    $('dashChatSend').onclick=sendChat; $('dashChatInput').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();sendChat()}});
    $('globalChatSend').onclick=sendGlobalChat; $('globalChatInput').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();sendGlobalChat()}});
    setInterval(()=>{if(document.body.classList.contains('dashboard-mode') && document.querySelector('[data-dash-page="chat"].active')){loadGlobalChat();if(selectedRoom && !$('dashChatPanel').hidden)loadChat()}},7000);
    $('adminSearchBtn').onclick=searchAdminUser;
    if(!tg?.initData){$('dashSubStatus').textContent='Откройте SyncView через Telegram, чтобы авторизоваться.';return;}
    try {
      await Promise.all([loadProfile(),loadRooms(),loadPlans(),loadGlobalChat()]);
      connectGlobalChat();
      const settings=await request('/api/settings');
      applySeason(settings.theme||settings.global_theme||localStorage.getItem('syncview_season')||'winter');
      $('dashTheme').value=settings.theme||settings.global_theme||'winter'; $('globalTheme').value=settings.global_theme||'winter';
      await loadAdmin();
    } catch(e) { $('dashSubStatus').textContent=e.message; }
  }
  window.SyncViewDashboard={page,openRoom,refresh:async()=>{await loadProfile();await loadRooms()}};
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init);else init();
})();
