'use strict';

const $ = id => document.getElementById(id);
const gbp = pennies => new Intl.NumberFormat('en-GB', {style:'currency', currency:'GBP'}).format(pennies / 100);
const localMonth = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}`; };
const dateLabel = date => new Date(`${date}T12:00:00`).toLocaleDateString('en-GB',{day:'numeric',month:'short'});
const fullDate = date => new Date(`${date}T12:00:00`).toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'});
const periodLabel = () => `${fullDate(state.period_start)} – ${fullDate(state.period_end)}`;
let state = null;
let token = '';
let manualRequestID = '';
let csvText = '', csvName = '', preview = null;
let editingGenre = null, initialLimit = '';
let refreshVersion = 0, fileVersion = 0, toastTimer;

// All CSV and user-written values enter the document as text, never markup.
function el(tag, cls, value) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (value !== undefined) node.textContent = value;
  return node;
}
function option(value, label) { const node = el('option', '', label); node.value = value; return node; }
function showError(id, message) { $(id).textContent = message || ''; $(id).hidden = !message; }
function toast(message) {
  clearTimeout(toastTimer); $('toast').textContent = message; $('toast').hidden = false;
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4200);
}
async function api(path, data) {
  const response = await fetch(path, data === undefined ? {cache:'no-store'} : {
    method:'POST', headers:{'Content-Type':'application/json','X-App-Token':token}, body:JSON.stringify(data)
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || 'Something went wrong. Please try again.');
  return body;
}
async function refresh() {
  const version = ++refreshVersion;
  try {
    const month = $('month').value;
    const next = await api(`/api/state${month ? '?month='+encodeURIComponent(month) : ''}`);
    if (version !== refreshVersion) return;
    state = next; token = next.token;
    $('month').value = next.month;
    showError('loading-error', '');
    render();
  } catch (error) {
    showError('loading-error', `Couldn’t load your budget. ${error.message} If the app has stopped, start it again and refresh this page.`);
  }
}
function totals() {
  const sums = new Map(state.genres.map(g => [g.id, 0])); sums.set(null, 0);
  for (const t of state.transactions) sums.set(t.genre_id, (sums.get(t.genre_id) || 0) + t.amount);
  return sums;
}
function render() {
  $('period-range').textContent = periodLabel();
  $('open-payday').textContent = `Payday: day ${state.payday} · Change`;
  const sums = totals();
  const included = state.transactions.filter(t => !t.excluded);
  const untagged = state.transactions.filter(t => t.genre_id === null);
  const limited = state.genres.filter(g => !g.excluded && g.spending_limit !== null);
  const over = limited.filter(g => (sums.get(g.id) || 0) > g.spending_limit);
  $('total-spend').textContent = gbp(included.reduce((a,t)=>a+t.amount,0));
  $('untagged-count').replaceChildren(document.createTextNode(`${untagged.length} `), el('small','','transactions'));
  $('show-untagged').disabled = !untagged.length;
  $('over-count').replaceChildren(document.createTextNode(`${over.length} `), el('small','',over.length === 1 ? 'genre' : 'genres'));
  $('over-detail').textContent = over.length ? `${gbp(over.reduce((a,g)=>a+sums.get(g.id)-g.spending_limit,0))} above your genre limits.` : limited.length ? 'Within your genre limits so far.' : 'Set a genre limit to track your spending.';
  $('transaction-count').textContent = `${state.transactions.length} transactions · ${periodLabel()}`;
  const selected = $('genre-filter').value;
  $('genre-filter').replaceChildren(option('all','All genres'),option('untagged','Untagged'),...state.genres.map(g=>option(g.id,g.name)));
  $('genre-filter').value = [...$('genre-filter').options].some(o=>o.value===selected) ? selected : 'all';
  renderTransactions(); renderBreakdown(sums); renderGenreManagement();
}
function renderTransactions() {
  const query = $('search').value.trim().toLocaleLowerCase();
  const filter = $('genre-filter').value;
  const filtered = state.transactions.filter(t =>
    (filter==='all' || (filter==='untagged' ? t.genre_id===null : String(t.genre_id)===filter)) &&
    (!query || `${t.merchant} ${t.memo} ${t.subcategory} ${t.genre||''}`.toLocaleLowerCase().includes(query)));
  $('transactions').replaceChildren();
  const fragment = document.createDocumentFragment();
  for (const t of filtered) {
    const tr = el('tr');
    const date = el('td','date-cell',dateLabel(t.date)); date.title = t.date;
    const description = el('td');
    const merchant = el('span','merchant-name',t.merchant); merchant.title = t.memo;
    const kind = t.subcategory.toLowerCase()==='payment received' ? 'Card repayment' : t.amount<0 ? 'Refund / credit' : t.subcategory;
    description.append(merchant,el('span','transaction-subtitle',kind + (t.source==='manual' ? ' · Manual' : '')));
    if (t.source==='manual') {
      const remove = el('button','text-button manual-remove','Remove');
      remove.setAttribute('aria-label',`Remove manual transaction: ${t.merchant}, ${gbp(t.amount)}`);
      remove.addEventListener('click', async () => {
        if (!confirm(`Remove ${t.merchant} (${gbp(t.amount)})?`)) return;
        remove.disabled=true;
        try { await api('/api/manual/delete',{id:t.id}); await refresh(); toast('Manual transaction removed.'); }
        catch(error) {remove.disabled=false; toast(error.message);}
      });
      description.append(remove);
    }
    const amount = el('td',`amount${t.amount<0?' refund':''}`,gbp(t.amount));
    const genreCell = el('td');
    const select = el('select',`transaction-genre${t.genre_id===null?' untagged':''}`);
    select.setAttribute('aria-label',`Genre for ${t.merchant}, ${gbp(t.amount)}, ${dateLabel(t.date)}`);
    select.append(option('','Untagged'),...state.genres.map(g=>option(g.id,g.name)));
    select.value = t.genre_id ?? '';
    select.addEventListener('change', async () => {
      select.disabled = true;
      try {
        const id = select.value==='' ? null : Number(select.value);
        await api('/api/tag',{id:t.id,genre_id:id});
        // Update immediately without discarding keyboard focus on every tag.
        t.genre_id = id;
        const genre = state.genres.find(g=>g.id===id);
        t.genre = genre?.name ?? null; t.excluded = genre?.excluded ?? null;
        select.classList.toggle('untagged',id===null);
        const focusedID = t.id;
        render();
        const position = filtered.findIndex(r=>r.id===focusedID);
        $('transactions').querySelectorAll('select')[position]?.focus();
        toast(id===null ? 'Tag cleared. This merchant will be untagged in future imports.' : 'Genre saved. Remembered for this merchant’s future imports.');
      } catch(error) {
        select.value = t.genre_id ?? ''; select.disabled = false; toast(error.message);
      }
    });
    genreCell.append(select); tr.append(date,description,amount,genreCell); fragment.append(tr);
  }
  $('transactions').append(fragment);
  $('transaction-table').hidden = !filtered.length;
  $('empty-state').hidden = !!filtered.length;
  const hasTransactions = state.transactions.length > 0;
  const anyImports = state.total_transactions > 0;
  $('empty-title').textContent = hasTransactions ? 'No matching transactions' : anyImports ? 'A fresh page for this pay period' : 'Make this pay period yours';
  $('empty-description').textContent = hasTransactions ? 'Try another genre or change your search.' : anyImports ? 'No transactions in this pay period. Choose another period, add a transaction or import a CSV.' : 'Add a transaction or import a Barclaycard CSV to start organising your spending.';
  $('empty-import').hidden = hasTransactions;
  $('empty-import').textContent = anyImports ? 'Import CSV' : 'Import your first CSV';
  $('filter-count').textContent = `${filtered.length} of ${state.transactions.length} transactions`;
}
function breakdownItem(name, amount, limit, type, count) {
  const over = limit!==null && amount>limit;
  const div = el('div',`genre-item ${type || ''}${over?' over':''}`);
  const heading = el('div','genre-item-heading');
  const title = el('div','genre-title'); title.append(el('span','genre-dot'),el('span','',name));
  heading.append(title,el('span','genre-amount',gbp(amount))); div.append(heading);
  if (type==='excluded') {
    div.append(el('div','genre-detail','Not counted in spending')); return div;
  }
  if (limit!==null) {
    const progress = el('progress'); progress.max = Math.max(limit, 1); progress.value = Math.min(Math.max(amount,0),progress.max);
    progress.setAttribute('aria-label',`${name}: ${gbp(amount)} spent of ${gbp(limit)} limit`);
    div.append(progress);
  }
  const detail = el('div','genre-detail');
  detail.append(el('span','',limit!==null ? `of ${gbp(limit)}` : type==='untagged' ? `${count} to organise` : 'No limit set'));
  if (limit!==null) detail.append(el('span','',over ? `${gbp(amount-limit)} over` : `${gbp(limit-amount)} left`));
  div.append(detail); return div;
}
function renderBreakdown(sums) {
  const target = $('genre-breakdown'); target.replaceChildren();
  const included = state.genres.filter(g=>!g.excluded);
  included.sort((a,b)=>(sums.get(b.id)||0)-(sums.get(a.id)||0));
  if (!included.length) target.append(el('p','no-genres','Create your own genres—Groceries, Eating out, Transport, or whatever makes sense to you.'));
  for (const g of included) target.append(breakdownItem(g.name,sums.get(g.id)||0,g.spending_limit));
  const untagged = state.transactions.filter(t=>t.genre_id===null);
  if (untagged.length) target.append(breakdownItem('Untagged',sums.get(null)||0,null,'untagged',untagged.length));
  const excluded = state.genres.filter(g=>g.excluded && state.transactions.some(t=>t.genre_id===g.id));
  if (excluded.length) {
    target.append(el('p','excluded-heading','Excluded from spending'));
    for (const g of excluded) target.append(breakdownItem(g.name,sums.get(g.id)||0,null,'excluded'));
  }
}
function renderGenreManagement() {
  const target = $('genre-management-list'); target.replaceChildren();
  for (const g of state.genres) {
    const row = el('div','manage-row'); const label = el('div');
    label.append(el('strong','',g.name),el('small','',g.excluded ? 'Excluded from spending' : g.spending_limit!==null ? `${gbp(g.spending_limit)} per pay period` : 'No spending limit'));
    const button = el('button','button secondary','Edit'); button.addEventListener('click',()=>openGenre(g));
    button.setAttribute('aria-label',`Edit ${g.name}`); row.append(label,button); target.append(row);
  }
}
function openGenre(genre=null) {
  editingGenre = genre;
  $('genre-title').textContent = genre ? 'Edit genre' : 'Create a genre';
  $('genre-name').value = genre?.name || '';
  $('genre-excluded').checked = !!genre?.excluded;
  initialLimit = genre?.spending_limit!==null && genre?.spending_limit!==undefined ? (genre.spending_limit/100).toFixed(2) : '';
  $('genre-limit').value = initialLimit;
  $('limit-note').textContent = `A limit change applies to ${periodLabel()} and later pay periods. Earlier periods keep their limits. Exclusion applies to every period.`;
  toggleExcluded(); showError('genre-error',''); $('genre-dialog').showModal(); $('genre-name').focus();
}
function toggleExcluded() {
  $('genre-limit').disabled = $('genre-excluded').checked;
  $('limit-field').classList.toggle('disabled',$('genre-excluded').checked);
}
async function saveGenre(event) {
  event.preventDefault(); $('save-genre').disabled = true; showError('genre-error','');
  try {
    await api('/api/genre',{
      id:editingGenre?.id ?? null,name:$('genre-name').value,excluded:$('genre-excluded').checked,
      month:state.month,limit:$('genre-limit').value,
      update_limit:!editingGenre || $('genre-limit').value!==initialLimit
    });
    $('genre-dialog').close(); await refresh(); toast('Genre saved.');
  } catch(error) { showError('genre-error',error.message); }
  finally { $('save-genre').disabled = false; }
}
function openManual() {
  if (!state) return;
  $('manual-form').reset();
  const today=new Date();
  const date=`${localMonth()}-${String(today.getDate()).padStart(2,'0')}`;
  $('manual-date').value=date>=state.period_start && date<=state.period_end ? date : state.period_start;
  $('manual-genre').replaceChildren(option('auto','Use remembered genre'),option('','Untagged'),...state.genres.map(g=>option(g.id,g.name)));
  manualRequestID=Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,'0')).join('');
  showError('manual-error',''); $('manual-dialog').showModal(); $('manual-merchant').focus();
}
async function saveManual(event) {
  event.preventDefault(); $('save-manual').disabled=true; showError('manual-error','');
  try {
    const data={date:$('manual-date').value,merchant:$('manual-merchant').value,
      amount:$('manual-amount').value,kind:$('manual-kind').value,request_id:manualRequestID};
    const genre=$('manual-genre').value;
    if (genre!=='auto') data.genre_id=genre==='' ? null : Number(genre);
    const result=await api('/api/manual',data);
    $('manual-dialog').close(); $('month').value=result.period;
    $('search').value=''; $('genre-filter').value='all';
    await refresh(); toast('Transaction added.');
  } catch(error) {showError('manual-error',error.message);}
  finally {$('save-manual').disabled=false;}
}
function openImport() {
  if (!state) return;
  csvText=''; csvName=''; preview=null; fileVersion++;
  $('csv-file').value=''; $('file-label').textContent='Barclaycard transaction exports · up to 7 MB';
  $('import-preview').hidden=true; $('confirm-import').disabled=true;
  $('confirm-import').textContent='Import transactions'; showError('import-error','');
  $('import-dialog').showModal();
}
async function readFile() {
  const version = ++fileVersion;
  const file = $('csv-file').files[0];
  preview=null; $('confirm-import').disabled=true; $('import-preview').hidden=true; showError('import-error','');
  if (!file) return;
  $('file-label').textContent = file.name;
  try {
    if (file.size>7*1024*1024) throw new Error('Choose a CSV smaller than 7 MB.');
    const bytes = new Uint8Array(await file.arrayBuffer());
    let text;
    try { text = new TextDecoder('utf-8',{fatal:true}).decode(bytes); }
    catch { text = new TextDecoder('windows-1252').decode(bytes); }
    const next = await api('/api/preview',{csv:text});
    if (version!==fileVersion) return;
    csvText=text; csvName=file.name; preview=next; renderPreview();
  } catch(error) { if(version===fileVersion) showError('import-error',error.message); }
}
function renderPreview() {
  $('import-preview').hidden=false;
  $('new-count').textContent=preview.added; $('duplicate-count').textContent=preview.duplicates;
  $('invalid-count').textContent=preview.errors.length;
  const dates=preview.rows.map(r=>r.date).sort();
  $('import-range').textContent=dates.length ? `${preview.rows.length} valid transactions · CSV dates ${fullDate(dates[0])} – ${fullDate(dates.at(-1))}` : 'No valid transactions';
  showError('invalid-rows',preview.errors.length ? preview.errors.map(e=>`Row ${e.line}: ${e.message}`).join('\n') : '');
  $('preview-rows').replaceChildren();
  for (const r of preview.rows.slice(0,200)) {
    const tr=el('tr',r.duplicate?'duplicate':'');
    const description=el('td','',r.merchant); description.title=r.memo;
    tr.append(el('td','',dateLabel(r.date)),description,el('td','amount',gbp(r.amount)),el('td',r.duplicate?'':'status-new',r.duplicate?'Duplicate':'New · '+r.genre));
    $('preview-rows').append(tr);
  }
  if(preview.rows.length>200) { const tr=el('tr');const td=el('td','',`First 200 shown. All ${preview.rows.length} transactions will be processed.`);td.colSpan=4;tr.append(td);$('preview-rows').append(tr); }
  $('confirm-import').disabled=!!preview.errors.length || !preview.added;
  $('confirm-import').textContent=preview.added ? `Import ${preview.added} new transaction${preview.added===1?'':'s'}` : 'No new transactions';
}
async function confirmImport() {
  if(!preview || preview.errors.length || !preview.added) return;
  $('confirm-import').disabled=true; $('csv-file').disabled=true;
  try {
    const result=await api('/api/import',{csv:csvText,filename:csvName});
    $('import-dialog').close();
    if(result.periods.length && !result.periods.includes($('month').value)) $('month').value=result.periods.at(-1);
    csvText=''; preview=null; await refresh();
    toast(`${result.added} transactions imported. ${result.duplicates} duplicates skipped.`);
  } catch(error) {showError('import-error',error.message);$('confirm-import').disabled=false;}
  finally {$('csv-file').disabled=false;}
}
function stepMonth(delta) {
  const d=new Date(`${$('month').value || localMonth()}-01T12:00:00`); d.setMonth(d.getMonth()+delta);
  $('month').value=`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}`; refresh();
}
function openPayday() {
  if (!state) return;
  $('payday').value=state.payday;
  showError('payday-error',''); $('payday-dialog').showModal(); $('payday').focus();
}
async function savePayday(event) {
  event.preventDefault(); $('save-payday').disabled=true; showError('payday-error','');
  try {
    await api('/api/settings',{payday:Number($('payday').value)});
    $('payday-dialog').close(); $('month').value=''; await refresh();
    toast('Payday saved. Showing your current pay period.');
  } catch(error) {showError('payday-error',error.message);}
  finally {$('save-payday').disabled=false;}
}
$('month').value='';
$('month').addEventListener('change',()=>{if($('month').value) refresh();});
$('previous-month').addEventListener('click',()=>stepMonth(-1));
$('next-month').addEventListener('click',()=>stepMonth(1));
$('open-payday').addEventListener('click',openPayday);
$('payday-form').addEventListener('submit',savePayday);
$('search').addEventListener('input',()=>{if(state)renderTransactions();});
$('genre-filter').addEventListener('change',()=>{if(state)renderTransactions();});
$('show-untagged').addEventListener('click',()=>{$('genre-filter').value='untagged';$('search').value='';renderTransactions();$('transactions-heading').scrollIntoView({behavior:'smooth',block:'start'});});
$('open-manual').addEventListener('click',openManual);
$('manual-form').addEventListener('submit',saveManual);
$('open-import').addEventListener('click',openImport);
$('empty-import').addEventListener('click',openImport);
$('csv-file').addEventListener('change',readFile);
$('confirm-import').addEventListener('click',confirmImport);
$('add-genre').addEventListener('click',()=>{if(state)openGenre();});
$('manage-add-genre').addEventListener('click',()=>openGenre());
$('manage-genres').addEventListener('click',()=>{if(state){renderGenreManagement();$('genres-dialog').showModal();}});
$('genre-excluded').addEventListener('change',toggleExcluded);
$('genre-form').addEventListener('submit',saveGenre);
for(const button of document.querySelectorAll('.close-dialog')) button.addEventListener('click',()=>button.closest('dialog').close());
refresh();
