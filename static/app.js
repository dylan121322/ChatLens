// ChatLens — Frontend App
const API={async _fetch(path,method,body,timeout){const c=new AbortController();const ti=setTimeout(()=>c.abort(),timeout||30000);try{const o={method:method,headers:{'Content-Type':'application/json'},signal:c.signal};if(body)o.body=JSON.stringify(body);const r=await fetch('/api'+path,o);clearTimeout(ti);if(!r.ok){const tx=await r.text();let msg=tx;try{msg=JSON.parse(tx).error||tx}catch(e){}throw new Error(msg)}return r.json()}catch(e){clearTimeout(ti);if(e.name==='AbortError')throw new Error('请求超时');throw e}},get(p,to){return this._fetch(p,'GET',null,to)},post(p,b,to){return this._fetch(p,'POST',b,to)},put(p,b,to){return this._fetch(p,'PUT',b,to)}};
function toast(m,t){const e=document.createElement('div');e.className='toast '+(t||'success');e.textContent=m;document.body.appendChild(e);setTimeout(()=>e.remove(),2500)}
function escapeHtml(s){const d=document.createElement('div');d.textContent=s||'';return d.innerHTML}
const TM={meeting:{icon:'📋',name:'会议纪要'},chat_summary:{icon:'💬',name:'群聊总结'},article:{icon:'📄',name:'长文精读'}};
const TYPE_ICONS={group:'👥',contact:'👤',official:'📢',service:'🏢'};
const TYPE_NAMES={group:'群聊',contact:'联系人',official:'公众号',service:'服务号'};
let currentTypeFilter='group',liveActive=false,liveTimer=null,liveES=null,liveSince=0;

// ─── 主题切换 ─────────────────────────────────────────────────
function toggleTheme(){const h=document.documentElement;const b=document.getElementById('themeBtn');const cur=h.getAttribute('data-theme')||'dark';const n=cur==='dark'?'light':'dark';h.setAttribute('data-theme',n);b.textContent=n==='dark'?'🌓':'☀️';localStorage.setItem('theme',n)}
(function(){const t=localStorage.getItem('theme')||'dark';document.documentElement.setAttribute('data-theme',t);const b=document.getElementById('themeBtn');if(b)b.textContent=t==='dark'?'🌓':'☀️'})();

// ─── 面板切换 ─────────────────────────────────────────────────
function showPanel(name){
  ['chatPanel','extractPanel','filePanel','historyPanel'].forEach(id=>{const e=document.getElementById(id);if(e)e.style.display='none'});
  const m={chat:'chatPanel',extract:'extractPanel',file:'filePanel',history:'historyPanel'};
  const el=document.getElementById(m[name]||'chatPanel');
  if(el)el.style.display='block';
  if(name==='history')loadHistory();
}

// ─── 会话列表 ─────────────────────────────────────────────────
async function loadSessions(search){
  const el=document.getElementById('chatList');if(!el)return;
  const p=new URLSearchParams({limit:'200'});if(search)p.set('search',search);if(currentTypeFilter)p.set('type',currentTypeFilter);
  try{
    const sessions=await API.get('/sessions?'+p);
    const active=sessionStorage.getItem('activeChat');
    el.innerHTML=sessions.map(s=>`<div class="chat-item${active===s.username?' active':''}" style="display:flex;align-items:flex-start;gap:8px;" onclick="selectChat('${s.username.replace(/'/g,"\\'")}','${s.display_name.replace(/'/g,"\\'")}')"><span class="ct-badge">${TYPE_ICONS[s.chat_type]||'💬'}</span><div style="flex:1;min-width:0;"><div class="name">${s.display_name}</div><div class="preview">${escapeHtml(s.last_msg_text||'')}</div><div class="meta"><span>${s.last_sender||''}</span>${s.unread_count?`<span class="unread">${s.unread_count}</span>`:''}</div></div></div>`).join('');
    const ce=document.getElementById('sessionCount');if(ce)ce.textContent=sessions.length+' 个'+(TYPE_NAMES[currentTypeFilter]||'会话');
  }catch(e){console.error(e)}
}
function setTypeFilter(t,b){currentTypeFilter=t;document.querySelectorAll('.type-btn').forEach(x=>x.classList.remove('active'));if(b)b.classList.add('active');loadSessions()}
function selectChat(username,displayName){
  sessionStorage.setItem('activeChat',username);sessionStorage.setItem('activeChatName',displayName);
  document.getElementById('chatTitle').textContent='💬 '+displayName;
  document.getElementById('emptyState').style.display='none';
  showPanel('chat');loadMessages(username);loadSessions();updateSenderFilter();
}

// ─── 消息列表 ─────────────────────────────────────────────────
window._allMessages=[];window._senderSet=new Set();
async function loadMessages(username){
  const feed=document.getElementById('msgFeed'),info=document.getElementById('msgInfo');
  if(!feed)return;feed.innerHTML='<div style="text-align:center;padding:20px;color:var(--muted);">⏳ 加载中...</div>';
  const u=username||sessionStorage.getItem('activeChat');if(!u)return;
  try{
    const data=await API.get('/messages?chat='+encodeURIComponent(u)+'&limit=500',120000);
    if(info)info.textContent=data.count+' 条 · '+(data.source==='live'?'🔴实时解密':'💾缓存');
    if(!data.messages.length){feed.innerHTML='<div style="text-align:center;padding:30px;color:var(--muted);">📭 暂无消息</div>';document.getElementById('loadMoreRow').hidden=true;return}
    window._allMessages=data.messages.slice();
    window._senderSet=new Set(data.messages.map(m=>m.sender_name));
    updateSenderFilter();renderMsgFeed(window._allMessages);
    document.getElementById('loadMoreRow').hidden=false;
  }catch(e){feed.innerHTML='<div style="text-align:center;padding:20px;color:var(--red);">❌ '+escapeHtml(e.message)+'</div>'}
}
function renderMsgFeed(msgs){
  const feed=document.getElementById('msgFeed');if(!feed)return;
  feed.innerHTML=msgs.map(m=>{const t=new Date(m.create_time*1000);const ts=t.toLocaleDateString()+' '+t.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});return`<div class="msg-row" data-sender="${escapeHtml(m.sender_name)}" data-content="${escapeHtml((m.content||'').toLowerCase())}"><span class="msg-time">${ts}</span><strong class="msg-sender">${escapeHtml(m.sender_name)}</strong><span class="msg-text">${escapeHtml((m.content||'').substring(0,500))}</span></div>`}).join('');
  feed.scrollTop=feed.scrollHeight;
}
async function loadMore(){
  const u=sessionStorage.getItem('activeChat'),old=window._allMessages||[];if(!u||!old.length)return;
  const oldest=old[0];const btn=document.querySelector('#loadMoreRow button');btn.textContent='⏳ 加载中...';btn.disabled=true;
  try{
    const data=await API.get('/messages?chat='+encodeURIComponent(u)+'&limit=500&before='+oldest.create_time,120000);
    if(data.messages.length>0){window._allMessages=data.messages.concat(old);data.messages.forEach(m=>window._senderSet.add(m.sender_name));updateSenderFilter();renderMsgFeed(window._allMessages);document.getElementById('msgInfo').textContent=window._allMessages.length+'+ 条 · 🔴实时解密'}
    else{btn.textContent='✅ 已加载全部';setTimeout(()=>document.getElementById('loadMoreRow').hidden=true,2000)}
  }catch(e){btn.textContent='❌ '+escapeHtml(e.message)}
  btn.disabled=false;if(btn.textContent.includes('⏳'))btn.textContent='📥 加载更早的消息...';
}

// ─── 消息搜索 & 过滤 ──────────────────────────────────────────
function updateSenderFilter(){const sel=document.getElementById('senderFilter');if(!sel)return;const v=sel.value;sel.innerHTML='<option value="">全部发送者</option>'+[...window._senderSet].sort().map(s=>`<option value="${escapeHtml(s)}" ${s===v?'selected':''}>${escapeHtml(s)}</option>`).join('')}
function filterMessages(){
  const kw=(document.getElementById('msgSearch')?.value||'').toLowerCase();
  const sf=document.getElementById('senderFilter')?.value||'';
  document.querySelectorAll('.msg-row').forEach(r=>{
    const sender=r.dataset.sender||'';const content=r.dataset.content||'';
    const matchKw=!kw||content.includes(kw)||sender.toLowerCase().includes(kw);
    const matchSf=!sf||sender===sf;
    r.style.display=matchKw&&matchSf?'':'none';
    if(kw&&matchKw&&matchSf)r.classList.add('highlight');else r.classList.remove('highlight');
  });
}

// ─── 导出 & 归档 ──────────────────────────────────────────────
function exportChat(){
  const msgs=window._allMessages||[];if(!msgs.length){toast('没有消息可导出','error');return}
  const name=sessionStorage.getItem('activeChatName')||'chat';
  let md=`# ${name}\n\n`;
  msgs.forEach(m=>{const t=new Date(m.create_time*1000).toLocaleString();md+=`**[${t}] ${m.sender_name}:** ${m.content||''}\n\n`});
  const b=new Blob([md],{type:'text/markdown'});const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=name.replace(/[^a-zA-Z0-9一-鿿]/g,'_')+'.md';a.click();toast('✅ 已导出 '+msgs.length+' 条消息')}
async function archiveChat(){
  const msgs=window._allMessages||[];if(!msgs.length){toast('没有消息可归档','error');return}
  const u=sessionStorage.getItem('activeChat');try{const r=await API.post('/archive',{chat:u,messages:msgs.slice(0,1000)},30000);toast('✅ 已归档 '+r.count+' 条 → '+r.file)}catch(e){toast('归档失败: '+e.message,'error')}
}

// ─── 文件分析 ─────────────────────────────────────────────────
async function uploadFile(){
  const input=document.getElementById('fileInput');const sp=document.getElementById('fileSpinner');const res=document.getElementById('fileResult');
  if(!input.files[0]){toast('请选择文件','error');return}
  sp.classList.add('show');res.innerHTML='<span style="color:var(--yellow)">⏳ AI 分析中...</span>';
  const fd=new FormData();fd.append('file',input.files[0]);
  try{
    const ctrl=new AbortController();const t=setTimeout(()=>ctrl.abort(),180000);
    const r=await fetch('/api/file/summarize',{method:'POST',body:fd,signal:ctrl.signal});clearTimeout(t);
    const d=await r.json();
    if(d.error){res.innerHTML='<p style="color:var(--red)">❌ '+escapeHtml(d.error)+'</p>'}
    else{res.innerHTML=`<div class="result-card"><strong>📄 ${escapeHtml(d.filename)}</strong> (${d.content_length}字)<div style="margin-top:8px;white-space:pre-wrap;">${escapeHtml(d.summary||'')}</div><div class="muted" style="margin-top:4px;">${d.usage?.input||0}→${d.usage?.output||0} tokens</div></div>`}
  }catch(e){res.innerHTML='<p style="color:var(--red)">❌ '+escapeHtml(e.message)+'</p>'}
  sp.classList.remove('show');
}

// ─── AI 提取 ──────────────────────────────────────────────────
async function doExtract(){
  const username=sessionStorage.getItem('activeChat');if(!username){toast('请先选择一个会话','error');return}
  const btn=document.getElementById('extractBtn'),sp=document.getElementById('spinner'),st=document.getElementById('statusBar'),res=document.getElementById('result');
  btn.disabled=true;sp.classList.add('show');st.textContent='⏳ 正在读取消息...';res.innerHTML='';showPanel('extract');
  try{
    st.textContent='⏳ 调用 AI 中...';
    const data=await API.post('/extract',{chat_username:username,mode:document.getElementById('modeSelect').value,days:parseInt(document.getElementById('daysSelect').value),limit:parseInt(document.getElementById('limitInput').value)},180000);
    if(data.info){st.textContent='';res.innerHTML=`<div class="result-card" style="text-align:center;padding:32px;"><div style="font-size:48px;margin-bottom:8px;">📭</div><p style="color:var(--muted);margin-bottom:4px;">${escapeHtml(data.info)}</p><p class="muted" style="margin-bottom:16px;">试试扩大时间范围或换一个活跃的群聊</p><button class="btn btn-sm btn-primary" onclick="document.getElementById('daysSelect').value='0';doExtract()">🔍 查看全部历史</button></div>`;return}
    st.textContent=`✅ ${data.message_count} 条消息 · ${data.input_tokens}→${data.output_tokens} tokens`;renderResult(data)
  }catch(e){const m=e.message||String(e);st.textContent='';
    if(m.includes('超时'))res.innerHTML=`<div class="result-card"><p style="color:var(--yellow)">⏰ ${escapeHtml(m)}</p><p class="muted">减少消息条数或换个消息少的群试试。</p></div>`;
    else if(m.includes('API Key')||m.includes('未配置'))res.innerHTML=`<div class="result-card"><p style="color:var(--yellow)">🔑 ${escapeHtml(m)}</p><p class="muted">前往 <a href="/settings">设置页</a> 配置。</p></div>`;
    else res.innerHTML=`<div class="result-card"><p style="color:var(--red)">❌ ${escapeHtml(m)}</p></div>`
  }finally{btn.disabled=false;sp.classList.remove('show')}
}
function renderResult(data){const r=data.result||{};let h=`<div class="result-card"><div style="font-size:12px;color:var(--muted);margin-bottom:12px;">📊 ${data.message_count} 条消息 · ${data.input_tokens} → ${data.output_tokens} tokens</div>`;
  if(data.mode==='meeting'){h+=`<h3>📋 会议纪要</h3><p><strong>主题：</strong>${escapeHtml(r.topic||'N/A')}</p><p><strong>参与者：</strong>${(r.participants||[]).join('、')}</p>`;
    if(r.decisions?.length){h+='<h4>📌 决策</h4>';r.decisions.forEach(d=>h+=`<p>• <strong>${escapeHtml(d.content)}</strong>${d.proposed_by?' ('+escapeHtml(d.proposed_by)+')':''}</p>`)}
    if(r.action_items?.length){h+='<h4>✅ 待办</h4>';r.action_items.forEach(a=>h+=`<div class="action-item"><span>${escapeHtml(a.content)}</span>${a.assignee?`<span class="tag">${escapeHtml(a.assignee)}</span>`:''}${a.due_date&&a.due_date!=='未提及'?`<span class="tag">📅${escapeHtml(a.due_date)}</span>`:''}</div>`)}
    if(r.key_info?.length){h+='<h4>💡 关键信息</h4>';r.key_info.forEach(i=>h+=`<p>• ${escapeHtml(i)}</p>`)}
  }else if(data.mode==='chat_summary'){(r.main_topics||[]).forEach(t=>{h+=`<h4>📌 ${escapeHtml(t.topic)}</h4><p>${escapeHtml(t.summary)}</p>`;if(t.consensus&&t.consensus!=='未达成共识')h+=`<p><strong>共识：</strong>${escapeHtml(t.consensus)}</p>`});
    if(r.notable_info?.length){h+='<h4>💡 值得备忘</h4>';r.notable_info.forEach(n=>h+=`<p>• ${escapeHtml(n)}</p>`)}
    if(r.overall_sentiment)h+=`<p style="margin-top:8px;">整体氛围：${escapeHtml(r.overall_sentiment)}</p>`
  }else if(data.mode==='article'){h+=`<p><strong>一句话：</strong>${escapeHtml(r.one_liner||'')}</p>`;(r.core_points||[]).forEach(p=>h+=`<p>• <strong>${escapeHtml(p.point)}</strong></p>`)}
  h+='</div><div style="display:flex;gap:8px;margin-bottom:16px;"><button class="btn btn-sm btn-primary" onclick="copyResult()">📋 复制 Markdown</button><button class="btn btn-sm btn-ghost" onclick="doExtract()">🔄 重新提取</button></div>';
  if(data.source_text)h+=`<details><summary>📝 查看原文（${data.source_text.length} 字符）</summary><pre>${escapeHtml(data.source_text)}</pre></details>`;
  document.getElementById('result').innerHTML=h;window._lastResult=data}
async function copyResult(){const d=window._lastResult;if(!d)return;const r=d.result||{};const lines=['# '+((TM[d.mode]||{}).icon||'')+' '+(TM[d.mode]||{}).name+' — '+(d.chat_name||'')];
  if(d.mode==='meeting'){lines.push('**主题：**'+(r.topic||'N/A'),'');(r.decisions||[]).forEach(x=>lines.push('- '+x.content+(x.proposed_by?' ('+x.proposed_by+')':'')));(r.action_items||[]).forEach(x=>lines.push('- [ ] '+x.content+' — '+(x.assignee||'')+(x.due_date&&x.due_date!=='未提及'?' 📅'+x.due_date:'')))}
  else if(d.mode==='chat_summary'){(r.main_topics||[]).forEach(t=>{lines.push('## '+t.topic,t.summary,'')});(r.notable_info||[]).forEach(n=>lines.push('- '+n))}
  const md=lines.join('\n');try{await navigator.clipboard.writeText(md);toast('✅ 已复制')}catch(e){const ta=document.createElement('textarea');ta.value=md;document.body.appendChild(ta);ta.select();document.execCommand('copy');ta.remove();toast('✅ 已复制')}}

// ─── 历史 ─────────────────────────────────────────────────────
async function loadHistory(){const el=document.getElementById('historyList');if(!el)return;try{const items=await API.get('/history?limit=30');if(!items.length){el.innerHTML='<div class="empty"><div class="empty-icon">📋</div>暂无提取记录</div>';return}
  el.innerHTML=items.map(e=>`<div class="chat-item" onclick="viewHistory('${e.id}')"><div class="name">${(TM[e.mode]||{}).icon||'📝'} ${escapeHtml(e.chat_name)} · ${(TM[e.mode]||{}).name||e.mode}</div><div class="meta"><span>${(e.created_at||'').substring(0,16)}</span><span>${e.message_count}条 · ${e.input_tokens}+${e.output_tokens}t</span></div></div>`).join('')}catch(e){el.innerHTML='<p class="muted">加载失败: '+escapeHtml(e.message)+'</p>'}}
async function viewHistory(id){try{const d=await API.get('/history/'+id);if(d.result_json){renderResult({...d,result:d.result_json});showPanel('extract')}}catch(e){toast('加载失败','error')}}

// ─── 实时监测 ─────────────────────────────────────────────────
function toggleLive(){const btn=document.getElementById('liveBtn'),panel=document.getElementById('livePanel');const chat=sessionStorage.getItem('activeChat'),chatName=sessionStorage.getItem('activeChatName');if(!chat){toast('请先选择一个会话','error');return}
  liveActive=!liveActive;
  if(liveActive){btn.textContent='⏻ 停止';btn.classList.add('active');panel.style.display='block';liveSince=Math.floor(Date.now()/1000);document.getElementById('liveFeed').innerHTML='';startLiveSSE(chat);toast('🔴 实时监测 '+chatName)}
  else{btn.textContent='⏻ 实时';btn.classList.remove('active');stopLive();document.getElementById('liveStatus').textContent='已停止'}}
function startLiveSSE(chatUsername){stopLive();
  try{liveES=new EventSource('/api/live/stream');const st=document.getElementById('liveStatus');liveES.onopen=()=>{st.textContent='SSE 已连接'};liveES.onmessage=e=>{try{const d=JSON.parse(e.data);if(d.type==='connected'){st.textContent='SSE 已连接 · 等待...';return}appendLive(d)}catch(ex){}};liveES.onerror=()=>{st.textContent='SSE 断开 · 轮询中...';liveES.close();liveES=null;pollLive(chatUsername)}}catch(e){pollLive(chatUsername)}}
function appendLive(msg){const feed=document.getElementById('liveFeed'),st=document.getElementById('liveStatus');if(!feed)return;const div=document.createElement('div');div.className='msg-row';const t=msg.time_str||'';div.innerHTML=`<span class="msg-time">${t}</span><strong class="msg-sender">${escapeHtml(msg.chat||'')}</strong><span class="msg-text">${escapeHtml(msg.sender||'')}: ${escapeHtml((msg.summary||'').substring(0,200))}</span>`;feed.appendChild(div);feed.scrollTop=feed.scrollHeight;while(feed.children.length>200)feed.firstChild.remove();st.textContent='收到新消息 · '+new Date().toLocaleTimeString();
  if(msg.username===sessionStorage.getItem('activeChat')&&window._allMessages){window._allMessages.push({local_id:msg.timestamp,create_time:msg.timestamp,sender_name:msg.sender,content:msg.summary,msg_type:msg.msg_type});renderMsgFeed(window._allMessages)}}
function stopLive(){if(liveES){liveES.close();liveES=null}if(liveTimer){clearTimeout(liveTimer);liveTimer=null}}
async function pollLive(chatUsername){if(!liveActive)return;try{const data=await API.get('/messages/live?chat='+encodeURIComponent(chatUsername)+'&since='+liveSince);liveSince=data.server_time||Math.floor(Date.now()/1000);if(data.messages?.length){document.getElementById('liveStatus').textContent='+'+data.messages.length+' 条 · '+new Date().toLocaleTimeString();data.messages.forEach(m=>appendLive({chat:sessionStorage.getItem('activeChatName')||'',timestamp:m.create_time,time_str:new Date(m.create_time*1000).toLocaleTimeString(),sender:m.sender_name,summary:m.content,is_group:true}))}}catch(e){}liveTimer=setTimeout(()=>pollLive(chatUsername),2000)}

// ─── 启动 ─────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('.type-btn').forEach(b=>b.addEventListener('click',()=>setTypeFilter(b.dataset.type,b)));
  loadSessions();
  const active=sessionStorage.getItem('activeChat'),activeName=sessionStorage.getItem('activeChatName');
  if(active&&activeName){document.getElementById('chatTitle').textContent='💬 '+activeName;document.getElementById('emptyState').style.display='none';showPanel('chat');loadMessages(active)}
  const savedDays=sessionStorage.getItem('extractDays');if(savedDays){const s=document.getElementById('daysSelect');if(s)s.value=savedDays}
  const savedMode=sessionStorage.getItem('extractMode');if(savedMode){const s=document.getElementById('modeSelect');if(s)s.value=savedMode}
  const ms=document.getElementById('modeSelect'),ds=document.getElementById('daysSelect');if(ms)ms.addEventListener('change',()=>sessionStorage.setItem('extractMode',ms.value));if(ds)ds.addEventListener('change',()=>sessionStorage.setItem('extractDays',ds.value));
  const si=document.getElementById('searchInput');if(si){let t;si.addEventListener('input',()=>{clearTimeout(t);t=setTimeout(()=>loadSessions(si.value),250)})}
  document.addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey))doExtract()});
});
