/* Centralized India-first currency formatting utility for BizNova.
 * Uses en-IN Indian digit grouping (thousands, lakhs, crores) and INR (₹) by default.
 * All authoritative financial calculations remain integer paise / numeric; formatting is display-only.
 */
(() => {
  'use strict';

  const CURRENCY_SYMBOLS = { INR: '₹', USD: '$', EUR: '€', GBP: '£' };
  const DENOMINATIONS_INR = [500, 200, 100, 50, 20, 10];

  const _inrFormatters = new Map();
  function _getIntl(currency, maxFraction, minFraction) {
    const code = (currency || 'INR').toUpperCase();
    const locale = code === 'INR' ? 'en-IN' : 'en-US';
    const key = `${locale}:${code}:${minFraction}:${maxFraction}`;
    if (!_inrFormatters.has(key)) {
      _inrFormatters.set(key, new Intl.NumberFormat(locale, {
        style: 'currency',
        currency: code,
        minimumFractionDigits: minFraction,
        maximumFractionDigits: maxFraction,
      }));
    }
    return _inrFormatters.get(key);
  }

  /** Format a rupee amount using en-IN Indian grouping (e.g. ₹1,25,000 or ₹1,250.50). */
  function formatINR(amount, options = {}) {
    const numeric = Number(amount);
    if (!Number.isFinite(numeric)) return '₹0';
    const maxFraction = Number.isInteger(options.maximumFractionDigits) ? options.maximumFractionDigits : 2;
    const minFraction = Number.isInteger(options.minimumFractionDigits) ? options.minimumFractionDigits : 0;
    return _getIntl('INR', maxFraction, Math.min(minFraction, maxFraction)).format(numeric);
  }

  /** Format a numeric amount in the workspace currency (defaults to INR). */
  function formatCurrency(amount, currency = 'INR', options = {}) {
    const code = (currency || document.body?.dataset.currency || 'INR').toUpperCase();
    const numeric = Number(amount);
    if (!Number.isFinite(numeric)) return `${CURRENCY_SYMBOLS[code] || ''}0`;
    const maxFraction = Number.isInteger(options.maximumFractionDigits) ? options.maximumFractionDigits : 2;
    const minFraction = Number.isInteger(options.minimumFractionDigits) ? options.minimumFractionDigits : 0;
    return _getIntl(code, maxFraction, Math.min(minFraction, maxFraction)).format(numeric);
  }

  /** Group integer digits using Indian (xx,xx,xxx) or international (xxx,xxx) grouping. */
  function groupDigits(digits, currency = 'INR') {
    const code = (currency || 'INR').toUpperCase();
    if (code !== 'INR') return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    if (digits.length <= 3) return digits;
    const tail = digits.slice(-3);
    let rest = digits.slice(0, -3);
    const groups = [];
    while (rest.length > 2) {
      groups.unshift(rest.slice(-2));
      rest = rest.slice(0, -2);
    }
    if (rest) groups.unshift(rest);
    return `${groups.join(',')},${tail}`;
  }

  /** Exact BigInt paise formatter (never loses precision to IEEE-754 float rounding). */
  function formatMoneyPaise(paise, currency = null, options = {}) {
    const code = (currency || document.body?.dataset.currency || 'INR').toUpperCase();
    let value;
    try {
      value = typeof paise === 'bigint' ? paise : BigInt(Math.trunc(Number(paise) || 0));
    } catch (_) {
      value = 0n;
    }
    const negative = value < 0n;
    if (negative) value = -value;
    const whole = value / 100n;
    const fraction = value % 100n;
    const grouped = groupDigits(whole.toString(), code);
    const symbol = CURRENCY_SYMBOLS[code] || `${code} `;
    const hideZeroDecimals = Boolean(options.trimZeroDecimals && fraction === 0n);
    const dec = hideZeroDecimals ? '' : `.${fraction.toString().padStart(2, '0')}`;
    return `${negative ? '-' : ''}${symbol}${grouped}${dec}`;
  }

  /** Short human hint in Indian units (Lakhs / Crores) for large rupee values. */
  function formatIndianUnits(amount) {
    const numeric = Math.abs(Number(amount) || 0);
    const sign = (Number(amount) || 0) < 0 ? '-' : '';
    if (numeric >= 1e7) return `${sign}₹${(numeric / 1e7).toFixed(2).replace(/\.?0+$/, '')} Cr`;
    if (numeric >= 1e5) return `${sign}₹${(numeric / 1e5).toFixed(2).replace(/\.?0+$/, '')} L`;
    return formatINR(amount);
  }

  window.BizNovaCurrency = Object.freeze({
    CURRENCY_SYMBOLS,
    DENOMINATIONS_INR,
    formatINR,
    formatCurrency,
    formatMoneyPaise,
    formatIndianUnits,
    groupDigits,
    symbol: code => CURRENCY_SYMBOLS[(code || 'INR').toUpperCase()] || '',
  });
})();
