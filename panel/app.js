const $ = (s) => document.querySelector(s),
  app = $('#app'),
  panel = $('#panel'),
  i = (n) => icons[n] || icons.CircleDot
const esc = (v) =>
  String(v)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
const nav = [
  ['Обзор', 'LayoutDashboard'],
  ['Источники', 'Radio'],
  ['Сайты', 'Globe2'],
  ['Рассылка', 'Send'],
  ['Люди', 'Users'],
  ['Система', 'Settings2'],
  ['Розыгрыши', 'Gift'],
]
const brands = {
  Telegram: [
    '#259bd8',
    '<path d="M21 3 2 10q-2 1 0 2l5 1.6 11-7.2-8.5 8.1.1 4 2.7-2.5 5.6 4c1 .6 1.7 0 2-1.4L23 4q.3-2-2-1"/>',
  ],
  Twitch: [
    '#8f4dfa',
    '<path fill-rule="evenodd" d="M4 2h18v13l-5 5h-5l-3 3H6v-3H2V6zM6 4v13h4v3l3-3h4l3-3V4zm4 3h2v6h-2zm5 0h2v6h-2z"/>',
  ],
  YouTube: [
    '#ef3c52',
    '<path fill-rule="evenodd" d="M1 7q.4-3 5-3h12q4.5 0 5 3v10q-.4 3-5 3H6q-4.5 0-5-3zm9 1v8l6-4z"/>',
  ],
  Kick: [
    '#15231c',
    '<path fill="#65f526" d="M3 3h6v6h2V7h2V5h2V3h6v6h-2v2h-2v2h2v2h2v6h-6v-2h-2v-2h-2v-2H9v6H3z"/>',
  ],
  VK: ['#327aff', '<path d="M2 5h4q1 9 5 10V5h4v6q3-1 5-6h4q-1 5-5 8 4 2 5 7h-4q-2-4-5-5v5Q3 21 2 5"/>'],
  MagicDrop: ['#7950de', 'Gift'],
  Caser: ['#cf6930', 'Box'],
  Upgrader: ['#217e6e', 'TrendingUp'],
  DogDrop: ['#bd4c7b', 'Zap'],
  CS2Gold: ['#b98825', 'ShieldCheck'],
  HarryDropper: ['#396dcc', 'Bolt'],
  BetBoom: ['#ca3b56', 'B'],
  Jabka: ['#359359', 'J'],
  '100Skins': ['#337ebc', '100'],
  DAST: ['#884ad2', 'D'],
}
function logo(n) {
  let [bg, x] = brands[n] || ['#aaa', 'Gift']
  return (
    '<span class="ico brand ' +
    (platforms.includes(n) ? 'network' : 'siteicon') +
    '" style="--color:' +
    bg +
    '">' +
    (x.startsWith('<') ? '<svg class="filled" viewBox="0 0 24 24">' + x + '</svg>' : icons[x] || x) +
    '</span>'
  )
}
const ico = (n, c = '') => '<span class="ico ' + c + '">' + i(n) + '</span>',
  button = (a, t, cl = 'btn', ic = '') =>
    '<button type="button" data-a="' + a + '" class="' + cl + '">' + (ic ? i(ic) : '') + t + '</button>',
  badge = (t, c = '') => '<span class="badge ' + c + '">' + t + '</span>',
  line = (a, b) => '<div class="line"><span>' + a + '</span><b>' + b + '</b></div>',
  section = (t) => '<h2 class="section">' + t + '</h2>',
  banner = (t, ic = 'Info') => '<div class="banner">' + i(ic) + '<span>' + t + '</span></div>',
  empty = (t, s = '') => '<div class="empty">' + i('Inbox') + '<strong>' + t + '</strong>' + s + '</div>'
function listing(a, icon, title, sub, extra = '') {
  return button(
    a,
    icon +
      '<div class="grow"><b>' +
      title +
      '</b><small>' +
      sub +
      '</small></div>' +
      extra +
      '<span class="go">' +
      i('ChevronRight') +
      '</span>',
    'listing',
  )
}
const tabs = (list, name, v) =>
  '<div class="tabs">' +
  list
    .map(
      (t, k) =>
        '<button type="button" aria-pressed="' +
        (k === v) +
        '" class="' +
        (k === v ? 'on' : '') +
        '" data-a="' +
        name +
        ':' +
        k +
        '">' +
        t +
        '</button>',
    )
    .join('') +
  '</div>'
const select = (id, list, v) =>
  '<select id="' +
  id +
  '" aria-label="' +
  ({
    brand: 'Фильтр по сайту',
    drawKind: 'Тип розыгрыша',
    drawSort: 'Порядок розыгрышей',
    source: 'Платформа',
    kind: 'Тип источника',
    delay: 'Интервал',
    ocr_seconds: 'Лимит ожидания OCR',
    threshold: 'Предупреждать при задержке',
  }[id] || 'Выбор') +
  '">' +
  list.map((t) => '<option ' + (t === v ? 'selected' : '') + '>' + t + '</option>').join('') +
  '</select>'
const setting = (title, desc, control) =>
  '<div class="setting"><div class="grow"><b>' +
  title +
  '</b><small>' +
  desc +
  '</small></div>' +
  control +
  '</div>'
const toggle = (a, on, title) =>
  '<button type="button" class="switch" role="switch" aria-label="' +
  esc(title) +
  '" aria-checked="' +
  !!on +
  '" data-a="' +
  a +
  '"></button>'
const platforms = ['Telegram', 'Twitch', 'YouTube', 'Kick', 'VK']
const state = {
  drawSite: 0,
  drawKind: 'Все типы',
  drawSort: 'Скоро конец',
  drawQuery: '',
  day: -1,
  page: 0,
  period: 0,
  filter: 0,
  platform: 'Все платформы',
  brand: 'Все сайты',
  userfilter: 0,
  sendtab: 0,
  casefilter: 0,
  limit: 60,
}
function toast(t) {
  let note = $('#note')
  note.textContent = t
  note.className = 'show'
  clearTimeout(toast.timer)
  toast.timer = setTimeout(() => (note.className = ''), 3400)
}
function page(k) {
  panel.close()
  $('#note').classList.remove('show')
  state.page = k
  render()
  if (k === 6) loadDraws()
  window.scrollTo(0, 0)
}
const card = (t) => '<div class="card">' + t + '</div>',
  pad = (t) => '<div class="card pad">' + t + '</div>',
  sub = (t) => '<p class="muted subtitle">' + t + '</p>',
  stack = (t) => '<div class="stack">' + t + '</div>'
const heading = (n, title, s) =>
  '<div class="row heroicon">' + logo(n) + '<div><h2>' + title + '</h2><small>' + s + '</small></div></div>'
const input = (id, t, v = '') =>
  '<input type="search" id="' +
  id +
  '" placeholder="' +
  t +
  '" aria-label="' +
  t +
  '" value="' +
  esc(v) +
  '" autocomplete="off">'
const locked = (t) => badge(i('LockKeyhole') + ' ' + t, 'vio')
function norm(t) {
  const raw = t
    .toLowerCase()
    .trim()
    .replace(/^https?:\/\//, '')
    .replace(/^@/, '')
  const dog = raw.match(/^dogdrop\.io\/\?g=[a-z0-9_-]+/)
  return dog ? dog[0] : raw.split(/[?#]/)[0].replace(/\/+$/, '')
}
const qmatch = (a, q) =>
  a
    .join(' ')
    .toLowerCase()
    .includes(norm(q || ''))
const partnerNames = (names) => names.join(', ') || 'Без привязки'
const selectedPartners = () =>
  Array.from(panel.querySelectorAll('input[name="partner"]:checked'), (el) => el.value)
function partnerPicker(names) {
  const items = allbrands.map(
    (n) =>
      '<label class="partner"><input type="checkbox" name="partner" value="' +
      n +
      '" ' +
      (names.includes(n) ? 'checked' : '') +
      '>' +
      logo(n) +
      '<span>' +
      n +
      '</span></label>',
  )
  return (
    '<fieldset class="partners"><legend>Партнёрские сайты</legend><div class="split"><small>Можно выбрать несколько</small><output id="partnerCount" class="badge vio">' +
    names.length +
    ' из ' +
    allbrands.length +
    '</output></div><div class="partnerGrid">' +
    items.join('') +
    '</div></fieldset>'
  )
}
function updateSelection() {
  const selected = selectedPartners()
  const save = panel.querySelector('[data-a^="savech:"]')
  let changed = false
  if (save) {
    const current = D.sources[Number(save.dataset.a.split(':')[1])].sites
    changed = current.length !== selected.length || selected.some((n) => !current.includes(n))
    save.disabled = !changed
  }
  $('#partnerCount').textContent =
    selected.length + ' из ' + allbrands.length + (changed ? ' · Не сохранено' : '')
}
panel.addEventListener('change', (e) => {
  if (e.target.name === 'partner') updateSelection()
})
const initData = new URLSearchParams(location.hash.slice(1)).get('tgWebAppData')
const native = window.TelegramWebviewProxy
function notifyTelegram(event, data = {}) {
  const payload = JSON.stringify(data)
  if (native) native.postEvent(event, payload)
  else if (window.parent !== window)
    window.parent.postMessage(
      JSON.stringify({ eventType: event, eventData: data }),
      'https://web.telegram.org',
    )
  else if (window.external?.notify)
    window.external.notify(JSON.stringify({ eventType: event, eventData: data }))
}
notifyTelegram('web_app_ready')
notifyTelegram('web_app_expand')
const clock = (t) => (t ? new Date(t * 1000).toLocaleTimeString('ru-RU', { timeZone: 'Europe/Moscow' }) : '—')
const stamp = (t) =>
  t
    ? new Date(t * 1000).toLocaleString('ru-RU', {
        timeZone: 'Europe/Moscow',
        day: '2-digit',
        month: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
      })
    : '—'
const duration = (t) => (t == null ? '—' : Number(t.toFixed(2)).toLocaleString('ru') + ' с')
const platform = (c) => platforms.find((n) => n.toUpperCase() === c.platform) || 'Другое'
const statusText = (x) =>
  ({
    online: 'В сети',
    connected: 'Подключён',
    starting: 'Запуск',
    unauthorized: 'Нет доступа',
    ready: 'Готов',
    processing: 'Обработка',
    reconnecting: 'Переподключение',
    joining: 'Вход в чаты',
    connecting: 'Подключение',
  })[x] || esc(x || 'Нет данных')
const byId = (items, test, fn, cap = 80) =>
  items
    .map((v, k) => [v, k])
    .filter(([v]) => test(v))
    .slice(0, cap)
    .map(([v, k]) => fn(v, k))
    .join('')
let D,
  allbrands = [],
  busy = false,
  trail = [],
  pending = null,
  draft = {},
  timer
function popup(title, body) {
  panel.innerHTML =
    '<div class="dialoghead split"><div class="row">' +
    (trail.length > 1 ? button('back', i('ArrowLeft') + '<span class="sr">Назад</span>', 'square') : '') +
    '<h2 id="heading">' +
    title +
    '</h2></div><button aria-label="Закрыть" class="square" data-a="close">' +
    i('X') +
    '</button></div><div class="dialogbody">' +
    body +
    '</div>'
  panel.setAttribute('aria-labelledby', 'heading')
  if (!panel.open) panel.showModal()
  panel.scrollTop = 0
  panel.querySelector('.square').focus()
}
function confirm(title, body, action, id, value, extra = {}, danger = false) {
  pending = { action, id, value, ...extra }
  popup(
    title,
    body +
      '<div class="btns">' +
      button('apply', danger ? 'Подтвердить' : 'Применить', danger ? 'danger' : 'primary') +
      button('back', 'Отмена') +
      '</div>',
  )
}
function back() {
  trail.pop()
  if (!trail.length) return panel.close()
  const { a, scroll, edits } = trail.pop()
  handle(a, true, edits)
  panel.scrollTop = scroll
}
async function sync(change) {
  if (busy) return
  clearTimeout(timer)
  busy = true
  document.body.classList.add('busy')
  const headers = { 'X-Telegram-Init-Data': initData || '' }
  try {
    if (!initData) throw Error('Открой панель кнопкой /admin в личном чате с ботом.')
    if (change) headers['Content-Type'] = 'application/json'
    const r = await fetch('api', {
      method: change ? 'POST' : 'GET',
      cache: 'no-store',
      headers,
      signal: AbortSignal.timeout(18000),
      body: change ? JSON.stringify({ ...change, ticket: D.ticket }) : undefined,
    })
    if ([401, 403].includes(r.status)) {
      D = null
      throw Error('Доступ только для владельца. Открой панель заново через /admin.')
    }
    if (r.status === 503) {
      if (!change) timer = setTimeout(() => sync(), 8000)
      throw Error('Сканер запускается или хранилище недоступно. Проверь состояние через несколько секунд.')
    }
    if (!r.ok)
      throw Error(r.status === 400 ? (await r.json()).error : 'Обнови данные перед следующим действием.')
    D = await r.json()
    allbrands = D.brands
    panel.close()
    render()
    if (D.result) toast(D.result)
  } catch (e) {
    panel.close()
    const note = e.name === 'Error' ? esc(e.message) : 'Связь прервалась. Проверь результат перед повтором.'
    if (!D)
      app.innerHTML =
        '<div class="welcome">' +
        ico('ShieldCheck') +
        '<h2>Вся халява</h2><p>' +
        note +
        '</p>' +
        button('refresh', 'Обновить', 'soft', 'RefreshCw') +
        '</div>'
    else
      popup(
        'Проверка состояния',
        banner(note, 'TriangleAlert') + button('refresh', 'Обновить данные', 'primary'),
      )
  } finally {
    busy = false
    document.body.classList.remove('busy')
  }
}
const drawSites = { caser: 'Caser', upgrader: 'Upgrader' }
const drawKinds = { wheel: 'Колесо', tickets: 'Билеты', auction: 'Аукцион', random: 'Рулетка', cs2: 'CS2' }
const rubles = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 })
const drawDate = new Intl.DateTimeFormat('ru-RU', {
  timeZone: 'Europe/Moscow', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
})
let draws, drawBusy = false, drawError = ''
function drawTabs() {
  return tabs(['Все', ...Object.values(drawSites)].map((label, k) => {
    const n = draws?.rows.filter(r => !k || drawSites[r.site] === label).length
    return label + ' <span>' + (n ?? '·') + '</span>'
  }), 'drawSite', state.drawSite)
}
function drawsPage() {
  return '<div class="drawToolbar">' +
    '<div id="drawTabs">' + drawTabs() + '</div>' +
    '<div class="drawFilters">' + input('drawQuery', 'Приз, автор или ссылка', state.drawQuery) +
    select('drawKind', ['Все типы', ...Object.values(drawKinds), 'Без депозита'], state.drawKind) +
    select('drawSort', ['Скоро конец', 'Дороже', 'Меньше людей', 'По автору'], state.drawSort) +
    '</div></div><div id="drawList">' + drawRows() + '</div>'
}
function drawRow(r) {
  const money = n => rubles.format(n) + ' ₽'
  const ticket = ['tickets', 'random', 'cs2'].includes(r.kind) && r.ticket
  const cost = r.free ? 'Без депозита' : ticket ? money(r.ticket) + ' за билет' :
    r.minimum ? 'от ' + money(r.minimum) : ''
  const time = r.end ? drawDate.format(r.end * 1000) : 'Без срока'
  const mode = r.hidden ? 'Скрытый срок' : r.manual ? (r.end ? 'Дедлайн' : 'Вручную') : 'Таймер'
  const pic = r.image ? '<img loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="" src="' +
    new URL(r.url).origin + r.image + '">' : ''
  return '<a class="drawEntry" target="_blank" rel="noopener noreferrer" href="' + esc(r.url) + '">' +
    '<span class="drawArt">' + i('Gift') + pic + '</span>' +
    '<span class="drawTitle"><b>' + esc(r.title) + (r.count > 1 ? ' × ' + r.count : '') + '</b>' +
    '<small><span class="' + r.site + '">' + drawSites[r.site] + '</span> · ' + esc(r.author) + '</small></span>' +
    '<span class="drawPrice">' + (r.price == null ? '—' : money(r.price)) + '</span>' +
    '<span class="drawType">' + esc(drawKinds[r.kind] || 'Розыгрыш') +
    (cost ? '<small>' + cost + '</small>' : '') + '</span>' +
    '<span class="drawUsers" title="Участники">' + i('Users') + (r.people ?? '—') + '</span>' +
    '<span class="drawTime' + (r.end && r.end - draws.now <= 1800 ? ' soon' : '') + '">' +
    time + '<small>' + mode + '</small></span>' + i('ArrowUpRight') + '</a>'
}
function drawRows() {
  if (drawError) return empty(drawError, button('refresh', 'Повторить', 'soft'))
  if (!draws) return empty('Получаю список…')
  const site = Object.keys(drawSites)[state.drawSite - 1]
  const notices = []
  for (const [key, s] of Object.entries(draws.sites)) {
    if (site && site !== key) continue
    const note = s.paused ? 'проверки на паузе' : s.failed || s.partial || s.stale ? 'данные неполные' :
      !s.at ? 'идёт первая проверка' : ''
    if (note) notices.push(drawSites[key] + ' — ' + note)
  }
  const rows = draws.rows.filter(r => (!site || r.site === site) &&
    (state.drawKind === 'Все типы' || (state.drawKind === 'Без депозита' ? r.free : drawKinds[r.kind] === state.drawKind)) &&
    qmatch([r.title, r.code, r.author, r.slug, r.url], state.drawQuery))
  const byTime = (a, b) => (a.end ?? Infinity) - (b.end ?? Infinity)
  const order = {
    'Дороже': (a, b) => (b.price ?? -1) - (a.price ?? -1),
    'Меньше людей': (a, b) => (a.people ?? Infinity) - (b.people ?? Infinity),
    'По автору': (a, b) => a.author.localeCompare(b.author, 'ru'),
  }[state.drawSort]
  rows.sort((a, b) => order?.(a, b) || byTime(a, b) || a.url.localeCompare(b.url))
  return (notices.length ? banner(notices.join(' · ')) : '') +
    '<div class="drawCaption"><span>Активные · ' + rows.length + '</span><span>Сроки по Москве</span></div>' +
    (rows.length ? card(rows.map(drawRow).join('')) :
      empty(state.drawQuery || state.drawKind !== 'Все типы' ? 'По фильтрам ничего нет' :
        notices.length ? 'Пока нет данных' : 'Активных розыгрышей нет'))
}
function paintDraws() {
  if (!$('#drawList')) return
  $('#drawTabs').innerHTML = drawTabs()
  $('#drawList').innerHTML = drawRows()
  const label = draws ? clock(draws.now) + ' МСК' : '—'
  $('.update').textContent = label
  $('.foot span').textContent = 'Обновлено в ' + label
}
async function loadDraws() {
  if (drawBusy || !D || state.page !== 6) return
  drawBusy = true
  try {
    const response = await fetch('draws', {
      cache: 'no-store', signal: AbortSignal.timeout(15000), headers: { 'X-Telegram-Init-Data': initData || '' },
    })
    if ([401, 403].includes(response.status)) {
      draws = null
      drawError = 'Открой панель заново через /admin'
    } else if (response.ok) {
      draws = await response.json()
      drawError = ''
    } else throw Error()
  } catch {
    drawError = 'Не удалось обновить розыгрыши'
  } finally {
    drawBusy = false
    paintDraws()
  }
}
setInterval(() => { if (!document.hidden) loadDraws() }, 45000)
document.addEventListener('visibilitychange', () => { if (!document.hidden) loadDraws() })
document.addEventListener('error', e => {
  if (e.target.matches?.('.drawArt img')) e.target.remove()
}, true)

function problems() {
  const s = D.status,
    rows = []
  if (!s.healthy || s.storage_ok === false)
    rows.push(['page:5', 'Ошибка сохранения', 'Проверь состояние сервиса'])
  for (const key of ['telegram', 'twitch', 'vk'])
    if (!['online', 'connected'].includes(s[key])) rows.push(['page:5', key, statusText(s[key])])
  if (s.twitch_missing_live?.length)
    rows.push(['missing', 'Twitch · чаты вне охвата', s.twitch_missing_live.length + ' в эфире'])
  if (D.totals.failed) rows.push(['queue', 'Ошибки отправки', D.totals.failed + ' сообщений'])
  for (const key in D.sites)
    if (D.sites[key].error) rows.push(['site:' + key, key, 'Ошибка последнего цикла'])
  if (s.youtube_last_scan?.failed)
    rows.push(['platform:2', 'Проверка YouTube', 'Ошибок · ' + s.youtube_last_scan.failed])
  return rows
}
function eventDetail(e) {
  const links = e.links
    .filter((l) => l.startsWith('https://'))
    .map(
      (l) =>
        '<a class="url" target="_blank" rel="noopener noreferrer" href="' +
        esc(l) +
        '">' +
        esc(l) +
        i('ExternalLink') +
        '</a>',
    )
    .join('')
  const steps = Object.entries(e.stages)
    .map(([title, t]) => '<li><b>' + esc(title) + '<span>' + duration(t) + '</span></b></li>')
    .join('')
  popup(
    'Путь события',
    heading(e.site, esc(e.site), stamp(e.at) + ' · ' + esc(e.source)) +
      links +
      line('Тип', esc(e.detail || e.kind)) +
      line('Результат', esc(e.status)) +
      line('Назначение', esc(e.audience)) +
      (steps ? '<ol class="timeline">' + steps + '</ol>' : '') +
      (e.seconds != null ? line('До группы', duration(e.seconds)) : '') +
      (e.status === 'Дубль' ? banner('Ссылка уже встречалась. Повтор пропущен.') : '') +
      button('openRules', 'Правила рассылки', 'link', 'ArrowRight'),
  )
}
function chRow(c, k) {
  const label = c.paused ? 'Пауза' : c.label ? statusText(c.label) : 'В базе'
  return listing(
    'ch:' + k,
    logo(platform(c)),
    esc(c.name),
    platform(c) + ' · ' + esc(partnerNames(c.sites)) + (c.ocr ? ' · OCR' : ''),
    badge(label, c.paused || !c.label || label === 'Офлайн' ? 'vio' : c.label === 'Вне охвата' ? 'warn' : ''),
  )
}
function sourceResults() {
  const test = (c) =>
    (state.platform === 'Все платформы' || state.platform === platform(c)) &&
    (state.brand === 'Все сайты' ||
      (state.brand === 'Без привязки' ? !c.sites.length : c.sites.includes(state.brand))) &&
    qmatch([c.name, c.id, ...c.sites], state.channels)
  const count = D.sources.filter(test).length
  return (
    '<div class="split resultInfo"><span class="count">Найдено · ' +
    count +
    '</span>' +
    button('jobs', 'Операции', 'link', 'History') +
    '</div>' +
    byId(D.sources, test, chRow, state.limit) +
    (count > state.limit
      ? button('moreSources', 'Ещё источники', 'btn')
      : count
        ? ''
        : empty('Каналы не найдены', button('clear', 'Сбросить фильтры', 'link')))
  )
}
function sources() {
  return (
    sub('У канала может быть несколько сайтов. Привязки влияют только на поиск.') +
    '<div class="sortbar">' +
    input('channels', 'Имя, ID или сайт', state.channels) +
    select('source', ['Все платформы', ...platforms], state.platform) +
    select('brand', ['Все сайты', 'Без привязки', ...allbrands], state.brand) +
    '</div>' +
    card('<div id="clist">' + sourceResults() + '</div>')
  )
}
function channel(c, k, edits) {
  const tw = c.platform === 'TWITCH',
    tg = c.platform === 'TELEGRAM'
  popup(
    'Источник',
    heading(platform(c), esc(c.name), platform(c)) +
      line('Состояние', c.paused ? 'На паузе' : c.label ? statusText(c.label) : 'В базе') +
      (tw || tg
        ? setting(
            'Сканирование',
            'При паузе канал останется в базе.',
            toggle('pause:' + k, !c.paused, 'Сканирование'),
          ) +
          (tg && c.allowOcr
            ? setting(
                'Распознавать фото',
                'Облачный OCR для промокодов',
                toggle('ocr:' + k, c.ocr, 'Распознавать фото'),
              )
            : '') +
          partnerPicker(edits ?? c.sites) +
          (tw
            ? setting(
                'Сайты из профиля',
                esc(partnerNames(c.auto)),
                c.manual ? button('auto:' + k, 'Вернуть из профиля', 'soft') : '',
              )
            : '') +
          '<div class="saveSites">' +
          button('savech:' + k, 'Сохранить сайты', 'primary') +
          '</div>' +
          button('remove:' + k, 'Удалить из сканера', 'link dangerText')
        : banner('Для этой платформы доступен просмотр.')),
  )
  if (tw || tg) updateSelection()
}
function addChannel(restore) {
  if (!restore)
    draft = { kind: 'Telegram', name: '', partners: allbrands.includes(state.brand) ? [state.brand] : [] }
  popup(
    'Добавить источник',
    '<form id="newch" class="form"><label>Платформа' +
      select('kind', platforms.slice(0, 2), draft.kind) +
      '</label><label>Ссылка, имя или ID' +
      input('channel', 'Например, t.me/team1uke', draft.name) +
      '</label>' +
      partnerPicker(draft.partners) +
      '<div id="err" role="alert"></div><button class="primary">Проверить источник</button></form>' +
      banner('Для Twitch без отметок сайты определятся автоматически.'),
  )
}
function newChannel() {
  const raw = norm($('#channel').value).replace(/^www\./, '')
  const kind = raw.startsWith('t.me/')
    ? 'Telegram'
    : raw.startsWith('twitch.tv/')
      ? 'Twitch'
      : $('#kind').value
  const name = raw.replace(/^(t\.me|twitch\.tv)\//, '')
  draft = { name, kind, partners: selectedPartners() }
  if (!(kind === 'Telegram' ? /^(?:[a-z0-9_]{1,32}|-100\d{5,15})$/ : /^[a-z0-9_]{1,25}$/).test(name))
    return ($('#err').innerHTML = banner('Проверь ссылку на канал или имя.'))
  const k = D.sources.findIndex((c) => platform(c) === kind && norm(c.name) === name)
  if (k >= 0)
    return ($('#err').innerHTML =
      banner('Источник уже есть. Измени сайты в карточке.') + chRow(D.sources[k], k))
  startDialog('newConfirm')
  confirm(
    'Новый источник',
    heading(kind, name, kind + ' · ' + partnerNames(draft.partners)) +
      banner(
        kind === 'Telegram'
          ? 'Сканер проверит доступ и при необходимости подпишется на публичный канал. Для чата нужно действующее членство.'
          : 'Вход в чат произойдёт при следующем выборе каналов.',
      ),
    'source_add',
    kind.toUpperCase(),
    name,
    { sites: draft.partners },
  )
}

const rules = [
  ['MagicDrop', 'Промокоды', 'magicdrop'],
  ['MagicDrop', 'Розыгрыши', 'magic_raffle'],
  ['Caser', 'Колёса автора', 'caser_wheel'],
  ['Caser', 'Билеты и ссылки', 'caser'],
  ['Upgrader', 'Розыгрыши', 'upgrader'],
  ['HarryDropper', 'С депозитом', 'harry_deposit'],
  ['HarryDropper', 'Без депозита и регистрация', 'harry_free'],
  ['HarryDropper', 'Неясные условия', 'harry_unknown'],
  ['CS2Gold', 'Розыгрыши', 'cs2gold'],
  ['DogDrop', 'Розыгрыши', 'dogdrop'],
  ['BetBoom', 'Колёса', 'betboom'],
  ['100Skins', 'Розыгрыши', '100skins'],
  ['Jabka', 'Промокоды', 'jabka'],
  ['DAST', 'Промокоды', 'dast.skin'],
]
const recipients = { owner: 'Владелец', group: 'Группа', subscribers: 'Подписчики' }
const dest = (flags) =>
  Object.keys(recipients)
    .filter((k) => flags[k])
    .map((k) => recipients[k])
    .join(' + ') || 'Выключено'
const ruleRow = ([site, title, key], k) =>
  button(
    'rule:' + k,
    logo(site) +
      '<div class="grow"><b>' +
      site +
      '</b><small>' +
      title +
      '</small></div>' +
      '<span class="destinations' +
      (Object.values(D.routes[key]).some(Boolean) ? '' : ' muted') +
      '">' +
      dest(D.routes[key]) +
      '</span><span class="go">' +
      i('ChevronRight') +
      '</span>',
    'listing route',
  )
let routeDraft, routeKey
function routeCategory(key) {
  return key.startsWith('harry_')
    ? 'harrydropper'
    : { magic_raffle: 'magicdrop', caser_wheel: 'caser' }[key] || key
}
function routeCount(key, flags) {
  return D.users.filter(
    (u) =>
      u.id > 0 &&
      u.active &&
      !u.banned &&
      ((flags.owner && u.id === D.recipient) || (flags.subscribers && u.prefs.includes(routeCategory(key)))),
  ).length
}
function updateRoute() {
  const changed = Object.keys(recipients).some((k) => D.routes[routeKey][k] !== routeDraft[k])
  const count = routeCount(routeKey, routeDraft)
  const legacy =
    !changed && routeDraft.owner && D.legacy_owner.includes(routeKey) && !D.sites.harrydropper.owner_enabled
  const off = !Object.values(routeDraft).some(Boolean)
  $('#routeSummary').textContent = off
    ? 'Рассылка выключена'
    : 'Получателей в боте · ' + (legacy ? 0 : count) + (routeDraft.group ? '   +   группа' : '')
  $('#routeSave').disabled = !changed
}
function rule(k, restore) {
  const [site, title, key] = rules[k]
  if (!restore || key !== routeKey) routeDraft = { ...D.routes[key] }
  routeKey = key
  const owner = D.users.find((u) => u.id === D.recipient)
  const ownerLabel =
    owner?.active && !owner.banned
      ? owner.login
        ? '@' + esc(owner.login)
        : 'ID ' + owner.id
      : 'Владелец не активен в боте'
  const hints = {
    owner: ownerLabel,
    group: 'Публикация в общем чате',
    subscribers:
      'Подписаны на ' +
      esc(D.categories[routeCategory(key)]) +
      ' · ' +
      routeCount(key, { subscribers: true }),
  }
  popup(
    'Правило рассылки',
    heading(site, title, site) +
      Object.entries(recipients)
        .map(
          ([id, label]) =>
            '<button type="button" class="setting audience" role="switch" aria-checked="' +
            routeDraft[id] +
            '" data-a="audience:' +
            id +
            '"><span class="grow"><b>' +
            label +
            '</b><small>' +
            hints[id] +
            '</small></span><span class="switch" aria-hidden="true"></span></button>',
        )
        .join('') +
      '<output id="routeSummary"></output>' +
      '<p class="routeNote">Если владелец подписан, он получит одну копию. Команда /stop и блокировки действуют всегда.</p>' +
      (key === 'magicdrop'
        ? banner('При выключенной группе коды с фото приходят текстом со ссылкой на оригинал.')
        : '') +
      (key === 'harry_unknown' ? banner('Сюда попадают и розыгрыши, условия которых сайт не вернул.') : '') +
      '<div class="btns"><button type="button" class="primary" id="routeSave" data-a="saveRoute:' +
      k +
      '">Сохранить</button>' +
      button('close', 'Отмена') +
      '</div>',
  )
  updateRoute()
}
function ruleDirectory() {
  const columns = Object.keys(recipients)
  const header =
    '<div class="ruleColumns" aria-hidden="true"><span>Сайт</span><span>Тип публикации</span>' +
    Object.values(recipients)
      .map((t) => '<span>' + t + '</span>')
      .join('') +
    '</div>'
  const sites = [...new Set(rules.map((r) => r[0]))]
  return (
    '<div class="directory">' +
    header +
    sites
      .map((name) => {
        const items = byId(
          rules,
          (r) => r[0] === name,
          ([site, title, key], k) => {
            const flags = D.routes[key]
            const summary = dest(flags)
            const marks = columns
              .map(
                (id) =>
                  '<span aria-hidden="true" class="mark' +
                  (flags[id] ? ' enabled' : '') +
                  '">' +
                  (flags[id] ? i('Check') : '–') +
                  '</span>',
              )
              .join('')
            return (
              '<button type="button" class="ruleEntry" data-a="rule:' +
              k +
              '" aria-label="' +
              site +
              ' · ' +
              title +
              ' · ' +
              summary +
              '"><span class="publication">' +
              title +
              '</span>' +
              marks +
              '<span class="routeText">' +
              summary +
              '</span><span class="go">' +
              i('ChevronRight') +
              '</span></button>'
            )
          },
        )
        return (
          '<section class="ruleGroup"><h2>' + logo(name) + name + '</h2><div>' + items + '</div></section>'
        )
      })
      .join('') +
    '</div>'
  )
}
function deadlineSettings() {
  const d = D.deadlines
  const flag = (key, title, hint = '') =>
    setting(title, hint, toggle('deadlineFlag:' + key, d[key], title))
  const field = (key, title, unit, max, min = 1) =>
    setting(title, '', '<label class="limitField"><input type="number" inputmode="numeric" required min="' +
      min + '" max="' + max + '" step="1" aria-label="' + title + '" name="' + key + '" value="' +
      d[key] + '">' + unit + '</label>')
  popup('Выгодные розыгрыши',
    '<form id="deadlines">' +
    flag('enabled', 'Личные напоминания', 'Только владельцу. Один раз на розыгрыш, без повторов при продлении.') +
    field('minimum', 'Призовой фонд от', '₽', 100000000, 0) +
    field('minutes', 'До окончания', 'мин', 180) +
    flag('hidden', 'Скрытые таймеры', 'Учитывать первый срок. Старые продления пропускать.') +
    section('Сайты') + flag('upgrader', 'Upgrader') + flag('caser', 'Caser') +
    section('Пределы от суммы всех призов') +
    flag('auction', 'Аукцион') + field('auction_pct', 'Ставка лидера до', '%', 1000) +
    flag('tickets', 'Билеты') + flag('random', 'Рулетка с билетами') +
    field('tickets_pct', 'Стоимость всех билетов до', '%', 1000) +
    flag('wheel', 'Колесо с равными шансами') +
    field('wheel_pct', 'Участники × мин. депозит до', '%', 1000) +
    '<div class="btns"><button class="primary" type="submit">Сохранить</button>' +
    button('close', 'Отмена') + '</div></form>')
}

function delivery() {
  const count = (D.totals.pending || 0) + (D.totals.failed || 0)
  const rows = D.queue.map((q, k) =>
    listing(
      'retry:' + k,
      ico('Send', q.state === 'failed' ? 'bad' : ''),
      '№' + q.id + ' · ' + q.categories.map((n) => n === 'deadline' ? 'Выгодный розыгрыш' : esc(D.categories[n])).join(', '),
      stamp(q.at) + ' · повторов ' + q.attempts,
      badge(q.state === 'failed' ? 'Отказ' : 'Ожидание', q.state === 'failed' ? 'bad' : 'vio'),
    ),
  )
  return (
    '<div class="sortbar routeTabs">' +
    tabs(['Правила', 'Очередь · ' + count], 'sendtab', state.sendtab) +
    '</div>' +
    (state.sendtab
      ? stack(
          banner(
            'Группа · ' +
              (D.status.group_pending || 0) +
              ' в очереди. Личные сообщения · ' +
              (D.totals.pending || 0) +
              ' ожидают, ' +
              (D.totals.failed || 0) +
              ' с отказом. Показаны последние 80 записей.',
          ) + card(rows.join('') || empty('Очередь личных сообщений пуста')),
        )
      : stack(card(listing('deadlines', ico('TrendingUp'), 'Выгодные розыгрыши',
          D.deadlines.enabled ? 'Только мне · от ' + D.deadlines.minimum.toLocaleString('ru-RU') +
            ' ₽ · за ' + D.deadlines.minutes + ' мин' : 'Напоминания выключены')) + ruleDirectory()))
  )
}
function caseRows() {
  return (
    byId(
      D.profiles,
      (p) => {
        const parts = [p.wheel, p.profile].filter(Boolean)
        return (
          qmatch([p.slug], state.caseq) &&
          [
            true,
            parts.some((x) => x.enabled && !x.error && x.checked),
            parts.some((x) => x.error),
            parts.some((x) => !x.enabled),
          ][state.casefilter]
        )
      },
      (p, k) =>
        listing(
          'profile:' + k,
          ico('UserRound'),
          esc(p.slug),
          ['wheel', 'profile']
            .map(
              (a, j) =>
                (j ? 'Билеты' : 'Колёса') +
                ' · ' +
                (!p[a]
                  ? '—'
                  : !p[a].enabled
                    ? 'пауза'
                    : p[a].error
                      ? 'ошибка'
                      : p[a].checked
                        ? 'вкл.'
                        : 'ожидание'),
            )
            .join(' / '),
        ),
      D.profiles.length,
    ) || empty('Нет профилей по фильтру')
  )
}
const siteName = (key) => D.brands.find((n) => n.toLowerCase() === key)
function siteRow(key) {
  const s = D.sites[key],
    title = siteName(key)
  return listing(
    'site:' + key,
    logo(title),
    title,
    s
      ? s.targets != null
        ? 'Адресов · ' + s.targets + ' · ошибок ' + s.failed
        : s.next_id
          ? 'Следующий №' + s.next_id
          : 'Проверка сайта'
      : 'Из каналов и чатов',
    s ? badge(s.paused ? 'Пауза' : duration(s.interval), s.paused ? 'vio' : '') : badge('Источники', 'vio'),
  )
}
function sitesPage() {
  return (
    sub('Автопоиск работает независимо от сообщений в чатах.') +
    card(Object.keys(D.sites).map(siteRow).join('')) +
    section('Из каналов и чатов') +
    card(
      D.brands
        .map((n) => n.toLowerCase())
        .filter((n) => !D.sites[n])
        .map(siteRow)
        .join(''),
    )
  )
}
function site(key, edits) {
  const s = D.sites[key],
    name = siteName(key)
  popup(
    name,
    (s
      ? setting(
          'Автопоиск',
          'Изменения вступят в силу после текущего цикла.',
          toggle('sitePause:' + key, !s.paused, 'Автопоиск'),
        ) +
        setting(
          'Интервал',
          'Базовое значение',
          select(
            'delay',
            s.choices.map((n) => n + ' с'),
            edits || s.interval + ' с',
          ),
        ) +
        line('Последняя проверка', stamp(s.at)) +
        (s.running ? line('Сейчас', s.checked + ' из ' + s.total) : '') +
        (s.error ? banner('Последний цикл завершился с ошибкой.', 'TriangleAlert') : '') +
        '<div class="btns">' +
        button('interval:' + key, 'Сохранить интервал', 'soft') +
        (s.paused ? '' : button('check:' + key, 'Проверить', 'btn', 'RefreshCw')) +
        '</div>'
      : '') +
      button('related:' + key, 'Связанные источники', 'link', 'Radio') +
      (rules.some((r) => r[0] === name)
        ? section('Рассылка') + byId(rules, (r) => r[0] === name, ruleRow)
        : '') +
      (key === 'caser'
        ? section('Профили Caser · ' + D.profiles.length) +
          '<div class="stack">' +
          button('newcase', 'Добавить автора', 'soft', 'Plus') +
          input('caseq', 'Имя автора', state.caseq) +
          tabs(['Все', 'Активные', 'Ошибки', 'Пауза'], 'casefilter', state.casefilter) +
          '</div><div id="caselist">' +
          caseRows() +
          '</div>'
        : ''),
  )
}
function profile(p, k) {
  popup(
    'Профиль Caser',
    heading('Caser', esc(p.slug), 'Автопоиск по автору') +
      ['wheel', 'profile']
        .map((key, j) => {
          const x = p[key],
            title = j ? 'Билеты' : 'Колёса'
          return x
            ? setting(
                title,
                esc(x.error || (x.checked ? 'Проверено · ' + x.checked + ' UTC' : 'Ожидает проверки')),
                toggle((j ? 'ticket' : 'wheel') + ':' + k, x.enabled, title),
              )
            : ''
        })
        .join('') +
      banner('Пауза сохраняет подписки и правила рассылки.'),
  )
}
const userLabel = (u) => esc(u.login ? '@' + u.login : u.name || u.id)
const userRow = (u, k) =>
  listing(
    'user:' + k,
    ico('UserRound'),
    userLabel(u),
    esc([u.login ? u.name : '', u.id].filter(Boolean).join(' · ')),
    u.owner
      ? locked('Владелец')
      : u.banned
        ? badge('Бан', 'bad')
        : badge(u.active ? 'Активен' : 'Остановил', u.active ? '' : 'vio'),
  )
function userResults() {
  return (
    byId(
      D.users,
      (u) =>
        qmatch([u.name, u.login, u.id], state.peoplesearch) &&
        [true, u.active && !u.banned, u.banned][state.userfilter],
      userRow,
      D.users.length,
    ) || empty('Пользователь не найден')
  )
}
function users() {
  return (
    sub('Пользователей · ' + D.users.length + '. Подписки выбирают сами пользователи через /menu.') +
    '<div class="sortbar">' +
    input('peoplesearch', 'Имя, @username или ID', state.peoplesearch) +
    tabs(['Все', 'Активные', 'Бан'], 'userfilter', state.userfilter) +
    button('subscriptions', 'Подписки', 'soft', 'Users') +
    '</div>' +
    card('<div id="ulist">' + userResults() + '</div>')
  )
}
const opts = {
  ocr_retry: [
    'Резервная попытка',
    'Повторное облачное распознавание при ошибке. Для обычных кодов проверяется всё фото.',
  ],
  economy: ['Экономия трафика', 'Замедлять фоновые проверки при высоком расходе.'],
  alerts: ['Предупреждения в Telegram', 'Администраторам при росте медианы за 15 минут. Минимум 3 замера.'],
}
const pref = (n) => setting(...opts[n], toggle('pref:' + n, D.settings[n], opts[n][0]))
function system() {
  const s = D.status
  return (
    sub('Сервис, общие настройки сканера и журнал изменений.') +
    '<div class="grid">' +
    pad(
      '<h2>Соединения</h2>' +
        ['telegram', 'twitch', 'vk', 'kick']
          .map((key, k) => line(['Telegram', 'Twitch', 'VK', 'Kick'][k], statusText(s[key])))
          .join('') +
        line('YouTube', stamp(s.youtube_checked_at)) +
        line('Сохранение базы', s.storage_ok === false ? 'Ошибка' : stamp(s.checkpoint_at)),
    ) +
    pad(
      '<h2>Распознавание фото</h2>' +
        line('Облачный OCR', statusText(s.ocr)) +
        line('Последняя обработка', duration(s.ocr_total_seconds)) +
        line('В очереди', s.ocr_pending || 0) +
        pref('ocr_retry') +
        setting(
          'Лимит ожидания',
          'На одну фотографию',
          select('ocr_seconds', ['4 с', '6 с', '8 с'], D.settings.ocr_seconds + ' с'),
        ) +
        button('platform:0', 'Каналы Telegram', 'link', 'Radio'),
    ) +
    pad(
      '<h2>Трафик · оценка UTC</h2>' +
        line('За месяц', (D.traffic.month_bytes / 1e9).toFixed(2) + ' ГБ') +
        line('Сегодня', (D.traffic.day_bytes / 1e6).toFixed(1) + ' МБ') +
        line('Множитель интервала', '×' + D.traffic.factor) +
        pref('economy'),
    ) +
    pad(
      '<h2>Оповещения</h2>' +
        pref('alerts') +
        setting(
          'Порог задержки',
          'От публикации до группы',
          select('threshold', ['3 с', '5 с', '8 с', '10 с'], D.settings.threshold + ' с'),
        ),
    ) +
    '</div>' +
    section('Изменения через панель') +
    pad(
      D.audit.map((a) => line(stamp(a.at), esc(a.text) + '<small>ID ' + a.uid + '</small>')).join('') ||
        empty('Изменений пока нет'),
    )
  )
}
function results() {
  const q = state.query || ''
  if (!q) return banner('Вставь ссылку на пост или укажи канал, пользователя, сайт или автора Caser.')
  const events = byId(
    D.events,
    (e) => qmatch([e.site, e.source, ...e.links], q),
    (e, k) => listing('event:' + k, logo(e.site), esc(e.site), stamp(e.at) + ' · ' + esc(e.status)),
    20,
  )
  return (
    (events || banner('В журнале за этот период данных нет.')) +
    byId(D.sources, (c) => qmatch([c.name, c.id, ...c.sites], q), chRow, 30) +
    byId(D.users, (u) => qmatch([u.name, u.login, u.id], q), userRow, 20) +
    byId(
      D.profiles,
      (p) => qmatch(['raffles.caser.new/' + p.slug], q),
      (p, k) => listing('profile:' + k, logo('Caser'), esc(p.slug), 'Профиль Caser'),
      20,
    ) +
    D.brands
      .filter((n) => qmatch([n], q))
      .map((n) => siteRow(n.toLowerCase()))
      .join('')
  )
}

function startDialog(a) {
  if (!panel.open) trail = []
  if (trail.length) {
    const entry = trail.at(-1)
    entry.scroll = panel.scrollTop
    if (entry.a.startsWith('ch:')) entry.edits = selectedPartners()
    if (entry.a.startsWith('site:')) entry.edits = $('#delay')?.value
  }
  trail.push({ a, scroll: 0 })
}
function handle(a, restore = false, edits) {
  if (busy) return
  const [cmd, arg] = a.split(':'),
    k = Number(arg)
  if (cmd === 'refresh') {
    if (D && state.page === 6) {
      panel.close()
      return loadDraws()
    }
    return sync()
  }
  if (!D) return
  const c = D.sources[k],
    p = D.profiles[k],
    u = D.users[k],
    r = rules[k],
    s = D.sites[arg]
  const source = c ? { name: c.name, platform: c.platform } : {}
  switch (cmd) {
    case 'day':
      state.day = state.day === k ? -1 : k
      return render()
    case 'close':
      return panel.close()
    case 'back':
      return back()
    case 'apply':
      if (pending) return sync(pending)
      return
    case 'page':
      return page(k)
    case 'drawSite':
      state.drawSite = k
      return paintDraws()
    case 'filter':
    case 'userfilter':
    case 'sendtab':
      state[cmd] = k
      return render()
    case 'expand':
      state.expanded = !state.expanded
      return render()
    case 'periodSet':
      state.period = k
      state.day = -1
      panel.close()
      return render()
    case 'openRules':
      state.sendtab = 0
      return page(3)
    case 'queue':
      state.sendtab = 1
      return page(3)
    case 'platform':
    case 'related':
    case 'clear':
      state.platform = cmd === 'platform' ? platforms[k] : 'Все платформы'
      state.brand = cmd === 'related' ? siteName(arg) : 'Все сайты'
      state.channels = ''
      return page(1)
    case 'moreSources':
      state.limit += 100
      $('#clist').innerHTML = sourceResults()
      return
    case 'casefilter':
      state.casefilter = k
      $('#caselist').innerHTML = caseRows()
      panel.querySelectorAll('[data-a^="casefilter:"]').forEach((el, j) => {
        el.classList.toggle('on', j === k)
        el.setAttribute('aria-pressed', j === k)
      })
      return
    case 'deadlineFlag':
      return panel.querySelector('[data-a="' + a + '"]').setAttribute('aria-checked',
        panel.querySelector('[data-a="' + a + '"]').getAttribute('aria-checked') !== 'true')
    case 'audience': {
      routeDraft[arg] = !routeDraft[arg]
      panel.querySelector('[data-a="audience:' + arg + '"]').setAttribute('aria-checked', routeDraft[arg])
      return updateRoute()
    }
    case 'savech':
      return sync({ action: 'partners', id: c.id, value: selectedPartners(), ...source })
    case 'check':
      return sync({ action: 'check', id: arg })
  }
  startDialog(a)
  switch (cmd) {
    case 'deadlines':
      return deadlineSettings()
    case 'more':
      return popup(
        'Ещё',
        listing('page:2', ico('Globe2'), 'Сайты', 'Настройки проверок') +
          listing('page:4', ico('Users'), 'Люди', 'Подписки и блокировки') +
          listing('page:5', ico('Settings2'), 'Система', 'OCR, уведомления и журнал') +
          listing('refresh', ico('RefreshCw'), 'Обновить', 'Получить свежие данные'),
      )
    case 'missing':
      return popup(
        'Twitch · вне охвата',
        banner('Эти каналы в эфире. Сканер пока не читает их чаты.') +
          byId(
            D.sources,
            (c) => c.platform === 'TWITCH' && D.status.twitch_missing_live.includes(c.name.toLowerCase()),
            chRow,
            D.sources.length,
          ),
      )
    case 'problems':
      return popup(
        'Проверки',
        problems()
          .map(([x, t, b]) => listing(x, ico('TriangleAlert', 'warn'), t, b))
          .join('') || empty('Нет открытых проблем'),
      )
    case 'find':
      popup(
        'Поиск',
        input('query', 'Ссылка, имя, сайт или ID', state.query) + '<div id="results">' + results() + '</div>',
      )
      $('#query').focus()
      return
    case 'period':
      return popup(
        'Период сводки',
        ['Сегодня', 'Вчера', 'За 7 дней']
          .map((n, j) =>
            listing(
              'periodSet:' + j,
              ico('CalendarDays'),
              n,
              'Промокоды и розыгрыши',
              j === state.period ? i('Check') : '',
            ),
          )
          .join(''),
      )
    case 'stats':
      return popup(
        'Статистика за 7 дней',
        D.days
          .map((d) => line(d.date, d.known ? d.promo + ' промо · ' + d.raffle + ' розыгрышей' : 'Нет данных'))
          .join('') +
          banner(
            'Задержка — медиана времени от публикации в Telegram до отправки в группу. Журнал хранит до 400 событий.',
          ),
      )
    case 'event':
      return eventDetail(D.events[k])
    case 'jobs':
      return popup(
        'Последние операции',
        D.jobs.map((j) => line(esc(j.name), esc(j.result || 'Ожидает проверки'))).join('') ||
          empty('Нет операций'),
      )
    case 'ch':
      return channel(c, k, edits)
    case 'add':
      return addChannel(restore)
    case 'pause':
    case 'ocr':
      return confirm(
        cmd === 'pause' ? 'Сканирование' : 'Распознавание фото',
        heading(platform(c), esc(c.name), platform(c)) +
          line('После изменения', (cmd === 'pause' ? c.paused : !c.ocr) ? 'Включено' : 'Выключено'),
        cmd,
        c.id,
        cmd === 'pause' ? !c.paused : !c.ocr,
        source,
      )
    case 'auto':
      return confirm(
        'Вернуть автоопределение?',
        line('Сайты', esc(partnerNames(c.auto))),
        'partners',
        c.id,
        null,
        source,
      )
    case 'remove':
      return confirm(
        'Удалить источник?',
        heading(platform(c), esc(c.name), platform(c)) +
          banner('Привязки и настройки канала удалятся. История сохранится. Подписка Telegram останется.'),
        'remove',
        c.id,
        true,
        source,
        true,
      )
    case 'site':
      return site(arg, edits)
    case 'sitePause':
      return confirm(
        siteName(arg),
        banner(
          s.paused
            ? 'Возобновить автопоиск?'
            : 'Приостановить проверку сайта после текущего цикла? Поиск ссылок в чатах продолжится.',
        ),
        'site_pause',
        arg,
        !s.paused,
      )
    case 'interval':
      return confirm(
        'Интервал проверки',
        line('Сейчас', duration(s.interval)) + line('После', $('#delay').value),
        'interval',
        arg,
        parseInt($('#delay').value),
      )
    case 'profile':
      return profile(p, k)
    case 'wheel':
    case 'ticket': {
      const x = p[cmd === 'wheel' ? 'wheel' : 'profile']
      return confirm(
        esc(p.slug),
        line(cmd === 'wheel' ? 'Колёса' : 'Билеты', x.enabled ? 'Поставить на паузу' : 'Включить'),
        'target',
        x.id,
        !x.enabled,
        { slug: p.slug },
      )
    }
    case 'newcase':
      return popup(
        'Добавить автора',
        '<form id="newprof" class="form"><label>Логин или ссылка Caser' +
          input('slug', 'raffles.caser.new/author') +
          '</label><div id="err" role="alert"></div>' +
          banner('Первая проверка колёс и билетов пройдёт без рассылки.') +
          '<button class="primary">Добавить профиль</button></form>',
      )
    case 'rule':
      return rule(k, restore)
    case 'saveRoute':
      return confirm(
        'Изменить рассылку?',
        heading(r[0], r[1], r[0]) +
          line('Сейчас', dest(D.routes[r[2]])) +
          line('После', dest(routeDraft)) +
          '<div class="routeConfirm"><small>Изменение коснётся только новых публикаций.' +
          (routeDraft.owner && (!D.routes[r[2]].owner || D.legacy_owner.includes(r[2]))
            ? ' Владелец получит их даже без подписки на сайт.'
            : '') +
          '</small>' +
          (routeDraft.group && !D.routes[r[2]].group
            ? banner('Эти публикации увидит вся группа.', 'TriangleAlert')
            : '') +
          '</div>',
        'route',
        r[2],
        { ...routeDraft },
        { previous: D.routes[r[2]] },
      )
    case 'retry': {
      const q = D.queue[k]
      if (!q.retry)
        return popup(
          'Отправка №' + q.id,
          banner(
            q.state === 'pending'
              ? 'Сообщение уже в очереди. Ручной повтор недоступен.'
              : 'Подписка или право доступа изменились. Повтор недоступен.',
          ),
        )
      return confirm(
        'Повтор одной отправки',
        line('Номер', q.id) +
          banner('Telegram отклонил отправку. Бот заново проверит подписку, /stop и блокировку.'),
        'retry',
        q.id,
        true,
      )
    }
    case 'user':
      return popup(
        'Пользователь',
        line('Имя', esc(u.name)) +
          line('Telegram', userLabel(u)) +
          line('ID', u.id) +
          line('Подписки', u.prefs.map((n) => esc(D.categories[n])).join(', ') || 'Нет') +
          (u.owner
            ? locked('Владелец')
            : button(
                'ban:' + k,
                u.banned ? 'Разблокировать' : 'Заблокировать',
                u.banned ? 'soft' : 'btn dangerText',
              )),
      )
    case 'ban':
      return confirm(
        u.banned ? 'Снять бан?' : 'Заблокировать?',
        line('Пользователь', userLabel(u)) +
          banner(
            u.banned
              ? 'Пользователь сможет заново выбрать подписки.'
              : 'Подписки удалятся, ожидающие личные отправки отменятся.',
          ),
        'ban',
        u.id,
        !u.banned,
        {},
        !u.banned,
      )
    case 'subscriptions':
      return popup(
        'Подписки',
        Object.entries(D.categories)
          .map(([key, n]) =>
            line(esc(n), D.users.filter((x) => x.active && !x.banned && x.prefs.includes(key)).length),
          )
          .join(''),
      )
    case 'pref':
      return confirm(
        opts[arg][0],
        line('После', D.settings[arg] ? 'Выключено' : 'Включено') + banner(opts[arg][1]),
        'option',
        arg,
        !D.settings[arg],
      )
  }
}
panel.addEventListener('cancel', (e) => {
  if (trail.length > 1) {
    e.preventDefault()
    back()
  }
})
document.addEventListener('click', (e) => {
  const draw = e.target.closest('a.drawEntry')
  if (draw && !e.ctrlKey && !e.metaKey && !e.shiftKey &&
      (native?.postEvent || window.external?.notify || window.parent !== window) &&
      parseFloat(new URLSearchParams(location.hash.slice(1)).get('tgWebAppVersion')) >= 6.1) {
    notifyTelegram('web_app_open_link', { url: draw.href })
    e.preventDefault()
    return
  }
  const b = e.target.closest('[data-a]')
  if (b) handle(b.dataset.a)
})
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.code === 'KeyK') {
    e.preventDefault()
    handle('find')
  }
})
document.addEventListener('input', (e) => {
  const id = e.target.id,
    pair = {
      channels: ['clist', sourceResults],
      peoplesearch: ['ulist', userResults],
      query: ['results', results],
      caseq: ['caselist', caseRows],
      drawQuery: ['drawList', drawRows],
    }[id]
  if (pair) {
    state[id] = e.target.value
    $('#' + pair[0]).innerHTML = pair[1]()
  }
})
document.addEventListener('change', (e) => {
  const { id, value } = e.target
  if (id === 'drawKind' || id === 'drawSort') {
    state[id] = value
    return paintDraws()
  }
  if (id === 'brand' || id === 'source') {
    state[id === 'brand' ? id : 'platform'] = value
    state.limit = 60
    render()
  }
  if (id === 'threshold' || id === 'ocr_seconds') {
    e.target.value = D.settings[id] + ' с'
    startDialog('setOption')
    confirm(
      id === 'threshold' ? 'Порог задержки' : 'Лимит OCR',
      line('Сейчас', duration(D.settings[id])) + line('После', value),
      'option',
      id,
      parseInt(value),
    )
  }
})
document.addEventListener('submit', (e) => {
  e.preventDefault()
  if (busy) return
  if (e.target.id === 'deadlines') {
    const value = {}
    for (const [key, v] of new FormData(e.target)) value[key] = Number(v)
    for (const el of e.target.querySelectorAll('[role="switch"]'))
      value[el.dataset.a.split(':')[1]] = el.getAttribute('aria-checked') === 'true'
    return sync({action: 'deadlines', id: 'owner', value, previous: D.deadlines})
  }
  if (e.target.id === 'newch') return newChannel()
  const name = norm($('#slug').value)
    .replace(/^raffles\.caser\.(new|gg|one)\//, '')
    .replace(/\/r\/[a-z0-9_-]+$/, '')
  if (!/^[a-z0-9_-]{2,80}$/.test(name) || D.profiles.some((p) => p.slug === name))
    return ($('#err').innerHTML = banner('Проверь имя. Оно некорректно или уже есть в списке.'))
  sync({ action: 'caser_add', id: name })
})

const wordmark =
  '<svg width="34" height="30" viewBox="0 0 34 30" fill="currentColor" aria-hidden="true"><path d="M1 26 9 8h6L7 26zm10 0L21 3h6L17 26zm10 0 6-14h6l-6 14z"/></svg>'
function render() {
  const item = ([title, ic], k) =>
    '<button aria-label="' +
    title +
    '" title="' +
    title +
    '" class="nav' +
    (k === state.page ? ' chosen' : '') +
    '"' +
    (k === state.page ? ' aria-current="page"' : '') +
    ' data-a="page:' +
    k +
    '">' +
    i(ic) +
    '<span>' +
    title +
    '</span></button>'
  const s = D.status
  const connected =
    ['online', 'connected'].includes(s.telegram) &&
    ['online', 'connected'].includes(s.twitch) &&
    s.healthy &&
    s.storage_ok !== false
  const identity = D.users.find((v) => v.id === D.uid)
  const health =
    '<button data-a="problems" aria-label="' +
    (connected ? 'В сети' : 'Проверить подключения') +
    '" class="health ' +
    (connected ? 'ok' : 'warn') +
    '"><span class="dot"></span>' +
    (connected ? 'В сети' : 'Проверить') +
    '</button>'
  const find =
    '<button class="search" data-a="find" aria-label="Поиск">' +
    i('Search') +
    '<span>Поиск</span><kbd>Ctrl K</kbd></button>'
  const refresh =
    '<button data-a="refresh" aria-label="Обновить" class="refresh" title="Обновить">' +
    i('RefreshCw') +
    '</button>'
  app.innerHTML =
    '<aside><button data-a="page:0" class="logo" aria-label="Вся халява">' +
    wordmark +
    '<span>Вся халява</span></button>' +
    find +
    '<nav>' +
    [0, 6, 1, 2, 3].map(k => item(nav[k], k)).join('') +
    '<hr>' +
    nav
      .slice(4, 6)
      .map((n, k) => item(n, k + 4))
      .join('') +
    '</nav><div class="spacer"></div>' +
    '<div class="person">' +
    ico('UserRound') +
    '<div><b class="clip">' +
    (identity ? userLabel(identity) : D.uid) +
    '</b><small>Владелец</small></div></div></aside>' +
    '<main><div class="wrap"><header><div class="headtitle"><h1>' +
    nav[state.page][0] +
    '</h1>' +
    (state.page === 0 ? health : '') +
    '</div><span class="update">' +
    clock(D.now) +
    ' МСК</span>' +
    refresh +
    '<div class="mob">' +
    find +
    '</div>' +
    (state.page < 2
      ? '<button class="primary" aria-label="Добавить источник" data-a="add">' +
        i('Plus') +
        '<span class="desk">Добавить источник</span></button>'
      : '') +
    '</header>' +
    [home, sources, sitesPage, delivery, users, system, drawsPage][state.page]() +
    '<div class="foot"><span>Обновлено в ' +
    clock(D.now) +
    ' МСК</span>' +
    '</div></div></main>' +
    '<div class="bottom mob">' +
    [0, 6, 1, 3].map(k => item(nav[k], k)).join('') +
    button('more', i('Ellipsis') + '<span>Ещё</span>', 'nav ' + ([2, 4, 5].includes(state.page) ? 'chosen' : '')) +
    '</div>'
}
function plot() {
  const days = D.days.slice().reverse()
  const peak = Math.max(1, ...days.map((d) => Math.max(d.promo, d.raffle)))
  const step = 10 ** Math.floor(Math.log10(peak))
  const max = Math.max(4, 2 * Math.ceil((Math.ceil((peak / step) * 2) * step) / 4))
  const series = (key, color) => {
    let path = '',
      dots = '',
      prev = false
    days.forEach((d, k) => {
      if (!d.known) {
        prev = false
        return
      }
      let x = k * 100,
        y = 132 - (124 * d[key]) / max
      path += (prev ? 'L' : 'M') + x + ',' + y
      dots +=
        '<circle vector-effect="non-scaling-stroke" cx="' +
        x +
        '" cy="' +
        y +
        '" r="3" fill="' +
        color +
        '" stroke="var(--bg)" stroke-width="1.3"/>'
      prev = true
    })
    const area =
      days.every((d) => d.known) && key === 'promo'
        ? '<path d="' + path + 'V132H0Z" fill="url(#lines)"/>'
        : ''
    return (
      area +
      '<path d="' +
      path +
      '" vector-effect="non-scaling-stroke" fill="none" stroke="' +
      color +
      '" stroke-width="2" stroke-linejoin="round"/>' +
      dots
    )
  }
  const yLabels = [max, max / 2, 0]
    .map((v, k) => '<span style="top:' + (8 + 62 * k) + 'px">' + v.toLocaleString('ru-RU') + '</span>')
    .join('')
  const controls = days
    .map(
      (d, k) =>
        '<button type="button" aria-pressed="' +
        (state.day === 6 - k) +
        '" data-a="day:' +
        (6 - k) +
        '" class="sample" style="left:' +
        (100 * k) / 6 +
        '%" title="' +
        d.date +
        ' · ' +
        (d.known ? d.promo + ' промокодов, ' + d.raffle + ' розыгрышей' : 'нет данных') +
        '"><span>' +
        d.date +
        '</span></button>',
    )
    .join('')
  return (
    '<div class="plot"><div class="axis">' +
    yLabels +
    '</div><svg aria-hidden="true" viewBox="0 0 600 140" preserveAspectRatio="none"><defs><pattern id="lines" width="5" height="5" patternUnits="userSpaceOnUse"><path d="M0 5L5 0" stroke="var(--accent)" stroke-width="1" opacity=".14"/></pattern></defs><path d="M0 8H600M0 70H600M0 132H600" stroke="var(--line)" stroke-dasharray="3 3" fill="none"/>' +
    series('promo', 'var(--accent)') +
    series('raffle', 'var(--blue)') +
    '</svg>' +
    controls +
    '</div>'
  )
}
function home() {
  const s = D.status,
    issues = problems(),
    p = state.day >= 0 ? state.day : state.period
  const week = state.day < 0 && p === 2,
    days = week ? D.days : [D.days[p]]
  const sum = (n) => (days.some((d) => d.known) ? days.reduce((a, d) => a + d[n], 0) : '—')
  const values = [sum('promo'), sum('raffle'), duration(week ? D.median : days[0].median)]
  const range = state.day >= 0 ? D.days[p].date : ['Сегодня', 'Вчера', 'За 7 дней'][p]
  const stats =
    '<section class="activity"><div class="split">' +
    '<h2>Сводка</h2>' +
    button('period', range + i('ChevronDown'), 'period') +
    '</div>' +
    '<div class="metrics">' +
    ['Промокоды', 'Розыгрыши', 'Задержка']
      .map((v, k) => '<div><small>' + v + '</small><strong>' + values[k] + '</strong></div>')
      .join('') +
    '</div>' +
    button('stats', 'Последние 7 дней' + i('ArrowUpRight'), 'chartTitle') +
    (D.days.filter((d) => d.known).length > 1
      ? plot()
      : '<p class="historyNote">График появится, когда будут данные за два дня.</p>') +
    '</section>'
  const networks = platforms
    .map((name, k) => {
      const count = D.sources.filter((c) => platform(c) === name).length
      const desc = [
        statusText(s.telegram),
        (s.twitch_live_joined ?? '—') + ' из ' + (s.twitch_live_total ?? '—') + ' чатов',
        s.youtube_last_scan ? s.youtube_last_scan.ok + ' проверено' : 'Нет данных',
        statusText(s.kick),
        statusText(s.vk),
      ][k]
      return (
        '<button type="button" class="networkRow" data-a="platform:' +
        k +
        '" aria-label="' +
        name +
        ' · ' +
        count +
        ' · ' +
        desc +
        '">' +
        logo(name) +
        '<b>' +
        name +
        '</b><small>' +
        desc +
        '</small><strong>' +
        count +
        '</strong></button>'
      )
    })
    .join('')
  const monitor =
    '<section class="connections"><div class="split">' +
    button('page:1', 'Источники ' + i('ArrowUpRight'), 'titlelink') +
    '<span class="total">' +
    D.sources.length +
    '</span></div>' +
    networks +
    '</section>'
  const alert = issues.length
    ? button(
        'problems',
        i('TriangleAlert') +
          '<span>' +
          issues[0][1] +
          ' · ' +
          issues[0][2] +
          '</span>' +
          (issues.length > 1 ? '<strong>Ещё ' + (issues.length - 1) + '</strong>' : '') +
          i('ChevronRight'),
        'alert',
      )
    : ''
  const filtered = D.events
    .map((e, k) => [e, k])
    .filter(
      ([e]) => [true, e.kind === 'Промокоды', e.kind !== 'Промокоды', e.status === 'Ошибка'][state.filter],
    )
  const ev = filtered
    .slice(0, state.expanded ? 400 : 15)
    .map(([e, k]) => eventRow(e, k))
    .join('')
  return (
    '<div class="overview">' +
    stats +
    monitor +
    '</div>' +
    alert +
    '<section class="stream"><div class="split feedtop"><h2>События</h2>' +
    tabs(['Все', 'Промо', 'Розыгрыши', 'Ошибки'], 'filter', state.filter) +
    '</div>' +
    '<div class="cols"><span>Время, МСК</span><span>Событие</span><span>Источник</span><span class="dest">Получатели</span><span>Задержка</span><span>Статус</span></div>' +
    (ev || empty(state.filter === 3 ? 'Ошибок в ленте нет' : 'За этот период данных нет')) +
    (filtered.length > 15
      ? button('expand', state.expanded ? 'Свернуть' : 'Показать все · ' + filtered.length, 'link')
      : '') +
    '</section>'
  )
}
function eventRow(e, k) {
  const sender = e.links.find((l) => /https:\/\/(t\.me|twitch\.tv)\//.test(l))
  const origin = sender ? sender.split('/')[3] : ''
  const name = origin && origin !== 'c' ? esc((e.source === 'Telegram' ? '@' : '') + origin) : esc(e.source)
  const time =
    new Date(e.at * 1000).toLocaleDateString('ru', { timeZone: 'Europe/Moscow' }) ===
    new Date(D.now * 1000).toLocaleDateString('ru', { timeZone: 'Europe/Moscow' })
      ? clock(e.at)
      : stamp(e.at)
  return button(
    'event:' + k,
    '<span class="time">' +
      time +
      '</span><div class="row">' +
      logo(e.site) +
      '<div><b>' +
      esc(e.site) +
      '</b><small>' +
      esc(e.detail || e.kind) +
      '</small></div></div><div class="src">' +
      (platforms.includes(e.source) ? logo(e.source) : i('Globe2')) +
      '<span class="clip">' +
      name +
      '</span></div><span class="dest">' +
      esc(e.audience) +
      '</span><span class="lag">' +
      duration(e.seconds) +
      '</span>' +
      badge(esc(e.status), e.status === 'Ошибка' ? 'bad' : e.status === 'Отправлено' ? '' : 'vio') +
      '<span class="go">' +
      i('ChevronRight') +
      '</span>',
    'event',
  )
}
sync()
