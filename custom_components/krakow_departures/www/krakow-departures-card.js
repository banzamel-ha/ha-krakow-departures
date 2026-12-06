// Karta Lovelace: tablica odjazdów z przystanku w Krakowie (integracja krakow_departures).
// Vanilla JS, shadowRoot, bez frameworków.

const KD_VERSION = '1.0.0';
const KD_TZ = 'Europe/Warsaw';
const KD_COLUMNS = ['direction', 'platform', 'delay', 'realtime'];

const KD_TRANSLATIONS = {
  pl: {
    title: 'Odjazdy',
    now: 'teraz',
    inMin: 'za {0} min',
    min: '{0} min',
    canceled: 'odwołany',
    noDepartures: 'Brak odjazdów w najbliższym czasie',
    loading: 'Pobieranie rozkładu…',
    noEntity: 'Nie znaleziono encji: {0}',
    noEntityConfig: 'Wybierz sensor odjazdów (…_next_departure)',
    platform: 'sł. {0}',
    live: 'Dane na żywo',
    scheduleOnly: 'Rozkład (brak danych na żywo)',
    delay: 'Opóźnienie',
    tram: 'Tramwaj',
    bus: 'Autobus',
    // edytor
    entity: 'Sensor odjazdów',
    cardTitle: 'Tytuł (puste = nazwa przystanku)',
    max_rows: 'Maks. liczba wierszy',
    show_platform: 'Pokaż słupek',
    compact: 'Tryb kompaktowy',
    hide_columns: 'Ukryj kolumny',
    tram_color: 'Kolor tramwajów',
    bus_color: 'Kolor autobusów',
    col_direction: 'Kierunek',
    col_platform: 'Słupek',
    col_delay: 'Opóźnienie',
    col_realtime: 'Ikona na żywo',
  },
  en: {
    title: 'Departures',
    now: 'now',
    inMin: 'in {0} min',
    min: '{0} min',
    canceled: 'canceled',
    noDepartures: 'No departures soon',
    loading: 'Loading timetable…',
    noEntity: 'Entity not found: {0}',
    noEntityConfig: 'Choose a departures sensor (…_next_departure)',
    platform: 'pl. {0}',
    live: 'Live data',
    scheduleOnly: 'Timetable (no live data)',
    delay: 'Delay',
    tram: 'Tram',
    bus: 'Bus',
    entity: 'Departures sensor',
    cardTitle: 'Title (empty = stop name)',
    max_rows: 'Max rows',
    show_platform: 'Show platform',
    compact: 'Compact mode',
    hide_columns: 'Hide columns',
    tram_color: 'Tram colour',
    bus_color: 'Bus colour',
    col_direction: 'Direction',
    col_platform: 'Platform',
    col_delay: 'Delay',
    col_realtime: 'Live icon',
  },
};

function kdLang(hass) {
  const lang = (hass && ((hass.locale && hass.locale.language) || hass.language)) || 'en';
  return String(lang).toLowerCase().startsWith('pl') ? 'pl' : 'en';
}

function kdT(hass, key, ...args) {
  const dict = KD_TRANSLATIONS[kdLang(hass)];
  let text = dict[key] !== undefined ? dict[key] : (KD_TRANSLATIONS.en[key] || key);
  args.forEach((arg, i) => { text = text.replace(`{${i}}`, arg); });
  return text;
}

class KrakowDeparturesCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._timer = null;
  }

  setConfig(config) {
    if (!config || !config.entity) {
      throw new Error('entity is required (sensor.<stop>_next_departure)');
    }
    this.config = {
      max_rows: 10,
      show_platform: true,
      compact: false,
      hide_columns: [],
      tram_color: '#1565c0',
      bus_color: '#2e7d32',
      ...config,
    };
    if (!Array.isArray(this.config.hide_columns)) {
      this.config.hide_columns = String(this.config.hide_columns).split(',').map(s => s.trim());
    }
    this._renderSkeleton();
    this._update();
  }

  set hass(hass) {
    const old = this._hass;
    this._hass = hass;
    const state = hass.states[this.config.entity];
    const langChanged = !old || kdLang(old) !== kdLang(hass);
    if (state !== this._stateObj || langChanged) {
      this._stateObj = state;
      this._update();
    }
  }

  connectedCallback() {
    // Minuty liczymy lokalnie co 15 s - bez czekania na odświeżenie sensora
    if (!this._timer) this._timer = setInterval(() => this._update(), 15000);
    this._update();
  }

  disconnectedCallback() {
    if (this._timer) clearInterval(this._timer);
    this._timer = null;
  }

  // ─────────────────────────────────────────────
  //  Pomocnicze
  // ─────────────────────────────────────────────
  _t(key, ...args) {
    return kdT(this._hass, key, ...args);
  }

  _esc(value) {
    return String(value === undefined || value === null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  _hidden(column) {
    if (column === 'platform' && !this.config.show_platform) return true;
    return this.config.hide_columns.includes(column);
  }

  _formatTime(date) {
    try {
      return date.toLocaleTimeString(kdLang(this._hass) === 'pl' ? 'pl-PL' : 'en-GB', {
        hour: '2-digit', minute: '2-digit', timeZone: KD_TZ,
      });
    } catch (e) {
      return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
    }
  }

  _timeLabel(seconds, expected) {
    const minutes = Math.floor(seconds / 60);
    if (minutes <= 0) return { text: this._t('now'), cls: 'now' };
    if (minutes < 60) {
      return { text: this._t(this.config.compact ? 'min' : 'inMin', minutes), cls: minutes <= 3 ? 'soon' : '' };
    }
    return { text: this._formatTime(expected), cls: 'clock' };
  }

  // ─────────────────────────────────────────────
  //  Render
  // ─────────────────────────────────────────────
  _renderSkeleton() {
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        ha-card { overflow: hidden; container-type: inline-size; }
        .header {
          display: flex; align-items: center; justify-content: space-between; gap: 8px;
          padding: 14px 16px 8px;
        }
        .title {
          font-size: 1.15em; font-weight: 600; color: var(--primary-text-color);
          display: flex; align-items: center; gap: 8px; min-width: 0;
        }
        .title span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .title ha-icon { color: var(--state-icon-color, var(--primary-color)); --mdc-icon-size: 22px; }
        .status { font-size: 0.75em; color: var(--secondary-text-color); display: flex; align-items: center; gap: 4px; white-space: nowrap; }
        .status .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--disabled-text-color, #888); }
        .status .dot.live { background: var(--success-color, #43a047); box-shadow: 0 0 0 0 rgba(67,160,71,.6); animation: kd-pulse 2s infinite; }
        @keyframes kd-pulse { 0% { box-shadow: 0 0 0 0 rgba(67,160,71,.6); } 70% { box-shadow: 0 0 0 6px rgba(67,160,71,0); } 100% { box-shadow: 0 0 0 0 rgba(67,160,71,0); } }

        .rows { padding: 0 8px 8px; }
        .row {
          display: grid;
          grid-template-columns: auto 1fr auto;
          align-items: center; gap: 10px;
          padding: 8px; border-radius: 10px;
        }
        .row + .row { border-top: 1px solid var(--divider-color); border-radius: 0; }
        .badge {
          min-width: 44px; padding: 4px 8px; border-radius: 8px;
          font-weight: 700; font-size: 1.05em; text-align: center; color: #fff;
          font-variant-numeric: tabular-nums; letter-spacing: .02em;
        }
        .main { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
        .direction {
          color: var(--primary-text-color); font-size: 1em;
          overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
        }
        .meta { color: var(--secondary-text-color); font-size: 0.8em; display: flex; gap: 8px; flex-wrap: wrap; }
        .right { display: flex; flex-direction: column; align-items: flex-end; gap: 2px; text-align: right; }
        .time {
          font-weight: 600; font-size: 1.05em; color: var(--primary-text-color);
          display: flex; align-items: center; gap: 4px; white-space: nowrap; font-variant-numeric: tabular-nums;
        }
        .time.now { color: var(--error-color, #db4437); }
        .time.soon { color: var(--warning-color, #ffa600); }
        .rt { --mdc-icon-size: 14px; color: var(--success-color, #43a047); }
        .delay { font-size: 0.8em; font-weight: 600; white-space: nowrap; }
        .delay.minor { color: var(--warning-color, #ffa600); }
        .delay.major { color: var(--error-color, #db4437); }
        .delay.early { color: var(--success-color, #43a047); }
        .row.canceled .badge { opacity: .5; }
        .row.canceled .direction, .row.canceled .time { text-decoration: line-through; color: var(--secondary-text-color); }
        .cancel-label { color: var(--error-color, #db4437); font-size: 0.8em; font-weight: 600; }

        .empty { padding: 16px; text-align: center; color: var(--secondary-text-color); }
        .warning { padding: 16px; color: var(--error-color, #db4437); }
        .footer { padding: 0 16px 10px; font-size: 0.7em; color: var(--secondary-text-color); opacity: .8; }

        /* Kompaktowy */
        .compact .header { padding: 10px 12px 4px; }
        .compact .row { padding: 4px 6px; gap: 8px; }
        .compact .badge { min-width: 36px; padding: 2px 6px; font-size: 0.95em; }
        .compact .meta { display: none; }
        .compact .footer { display: none; }

        /* Telefon / wąska kolumna */
        @container (max-width: 340px) {
          .row { gap: 8px; padding: 6px 4px; }
          .badge { min-width: 36px; font-size: 0.95em; }
          .status .label { display: none; }
        }
        /* Tablet / szeroka karta */
        @container (min-width: 600px) {
          .row { padding: 10px 12px; }
          .badge { min-width: 56px; font-size: 1.2em; }
          .direction { font-size: 1.1em; }
          .time { font-size: 1.2em; }
        }
      </style>
      <ha-card>
        <div id="wrap">
          <div class="header">
            <div class="title"><ha-icon id="title-icon" icon="mdi:bus-stop"></ha-icon><span id="title"></span></div>
            <div class="status" id="status"></div>
          </div>
          <div class="rows" id="rows"></div>
          <div class="footer" id="footer"></div>
        </div>
      </ha-card>
    `;
  }

  _update() {
    if (!this.shadowRoot || !this.config || !this._hass) return;
    const root = this.shadowRoot;
    const wrap = root.getElementById('wrap');
    if (!wrap) return;
    wrap.classList.toggle('compact', !!this.config.compact);

    const state = this._hass.states[this.config.entity];
    const rowsEl = root.getElementById('rows');
    if (!state) {
      root.getElementById('title').textContent = this.config.title || this._t('title');
      root.getElementById('status').innerHTML = '';
      root.getElementById('footer').textContent = '';
      rowsEl.innerHTML = `<div class="warning">${this._esc(this._t('noEntity', this.config.entity))}</div>`;
      return;
    }

    const attrs = state.attributes || {};
    root.getElementById('title').textContent = this.config.title || attrs.stop_name || state.attributes.friendly_name || this._t('title');

    const live = !!attrs.realtime_available;
    root.getElementById('status').innerHTML = `
      <span class="dot ${live ? 'live' : ''}"></span>
      <span class="label">${this._esc(this._t(live ? 'live' : 'scheduleOnly'))}</span>`;
    root.getElementById('footer').textContent = attrs.attribution || '';

    const nowMs = Date.now();
    const departures = (attrs.departures || [])
      .map(dep => {
        const expected = new Date(dep.expected);
        const scheduled = new Date(dep.scheduled);
        const ref = dep.canceled ? scheduled : expected;
        return { ...dep, _expected: expected, _seconds: (ref.getTime() - nowMs) / 1000 };
      })
      .filter(dep => dep._seconds > -30)
      .slice(0, Number(this.config.max_rows) || 10);

    const kinds = new Set(departures.map(d => d.type));
    root.getElementById('title-icon').setAttribute(
      'icon', kinds.size === 1 && kinds.has('tram') ? 'mdi:tram' : (kinds.size === 1 && kinds.has('bus') ? 'mdi:bus' : 'mdi:bus-stop'),
    );

    if (!departures.length) {
      const key = attrs.schedule_ready === false ? 'loading' : 'noDepartures';
      rowsEl.innerHTML = `<div class="empty">${this._esc(this._t(key))}</div>`;
      return;
    }

    rowsEl.innerHTML = departures.map(dep => this._rowHtml(dep)).join('');
  }

  _rowHtml(dep) {
    const color = dep.type === 'tram' ? this.config.tram_color : this.config.bus_color;
    const time = this._timeLabel(dep._seconds, dep._expected);
    const meta = [];
    if (!this._hidden('platform') && dep.platform) meta.push(`<span>${this._esc(this._t('platform', dep.platform))}</span>`);
    if (dep.canceled) meta.push(`<span class="cancel-label">${this._esc(this._t('canceled'))}</span>`);

    let delayHtml = '';
    if (!this._hidden('delay') && dep.realtime && !dep.canceled && dep.delay) {
      const cls = dep.delay < 0 ? 'early' : (dep.delay >= 5 ? 'major' : 'minor');
      const sign = dep.delay > 0 ? '+' : '−';
      delayHtml = `<span class="delay ${cls}" title="${this._esc(this._t('delay'))}">${sign}${Math.abs(dep.delay)} min</span>`;
    }
    const rtIcon = !this._hidden('realtime') && dep.realtime && !dep.canceled
      ? `<ha-icon class="rt" icon="mdi:access-point" title="${this._esc(this._t('live'))}"></ha-icon>` : '';
    const direction = this._hidden('direction') ? '' : `<div class="direction">${this._esc(dep.direction)}</div>`;

    return `
      <div class="row ${dep.canceled ? 'canceled' : ''}">
        <div class="badge" style="background:${this._esc(color)}" title="${this._esc(this._t(dep.type))}">${this._esc(dep.line)}</div>
        <div class="main">
          ${direction}
          ${meta.length ? `<div class="meta">${meta.join('')}</div>` : ''}
        </div>
        <div class="right">
          <div class="time ${dep.canceled ? '' : time.cls}">${rtIcon}${this._esc(time.text)}</div>
          ${delayHtml}
        </div>
      </div>`;
  }

  getCardSize() {
    return 1 + Math.min(Number(this.config && this.config.max_rows) || 10, 10);
  }

  static getConfigElement() {
    return document.createElement('krakow-departures-card-editor');
  }

  static getStubConfig(hass) {
    const entity = Object.keys((hass && hass.states) || {}).find(id =>
      id.startsWith('sensor.') && id.endsWith('_next_departure') &&
      Array.isArray(hass.states[id].attributes.departures));
    return { entity: entity || '', max_rows: 8 };
  }
}

// ─────────────────────────────────────────────
//  Edytor wizualny (ha-form)
// ─────────────────────────────────────────────
class KrakowDeparturesCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._form) this._form.hass = hass;
    else this._render();
  }

  _schema() {
    return [
      { name: 'entity', required: true, selector: { entity: { filter: { integration: 'krakow_departures', domain: 'sensor' } } } },
      { name: 'title', selector: { text: {} } },
      { name: 'max_rows', selector: { number: { min: 1, max: 50, mode: 'box' } } },
      {
        type: 'grid', name: '', schema: [
          { name: 'show_platform', selector: { boolean: {} } },
          { name: 'compact', selector: { boolean: {} } },
        ],
      },
      {
        name: 'hide_columns',
        selector: {
          select: {
            multiple: true,
            options: KD_COLUMNS.map(c => ({ value: c, label: kdT(this._hass, 'col_' + c) })),
          },
        },
      },
      {
        type: 'grid', name: '', schema: [
          { name: 'tram_color', selector: { text: {} } },
          { name: 'bus_color', selector: { text: {} } },
        ],
      },
    ];
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this._form) {
      this._form = document.createElement('ha-form');
      this._form.computeLabel = s => kdT(this._hass, s.name === 'title' ? 'cardTitle' : s.name);
      this._form.addEventListener('value-changed', ev => {
        const config = { ...ev.detail.value };
        Object.keys(config).forEach(k => {
          if (config[k] === '' || config[k] === undefined) delete config[k];
        });
        this._config = config;
        this.dispatchEvent(new CustomEvent('config-changed', { detail: { config }, bubbles: true, composed: true }));
      });
      this.appendChild(this._form);
    }
    this._form.hass = this._hass;
    this._form.data = {
      show_platform: true,
      compact: false,
      max_rows: 10,
      hide_columns: [],
      tram_color: '#1565c0',
      bus_color: '#2e7d32',
      ...this._config,
    };
    this._form.schema = this._schema();
  }
}

if (!customElements.get('krakow-departures-card')) {
  customElements.define('krakow-departures-card', KrakowDeparturesCard);
}
if (!customElements.get('krakow-departures-card-editor')) {
  customElements.define('krakow-departures-card-editor', KrakowDeparturesCardEditor);
}

// Rejestracja w wyborze kart edytora wizualnego
window.customCards = window.customCards || [];
if (!window.customCards.some(c => c.type === 'krakow-departures-card')) {
  window.customCards.push({
    type: 'krakow-departures-card',
    name: 'Kraków Departures Card',
    description: 'Tablica najbliższych odjazdów tramwajów i autobusów z przystanku w Krakowie.',
    preview: false,
  });
}

console.info(`%c KRAKOW-DEPARTURES-CARD %c v${KD_VERSION} `, 'color:#fff;background:#1565c0;font-weight:700', 'color:#1565c0');
