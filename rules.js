// Regole di calcolo e configurazione della struttura del report (modificabili liberamente)
window.REPORT_RULES = {
  // Sezioni visibili/attive del report (puoi impostare false per nascondere una sezione)
  sections: {
    impatto: true,
    prezzo: true,
    temperature: true,
    calcolatrice: true,
    notizie: true,
    fonti: true
  },

  // Soglia di direzione per frecce e pillole (%)
  directionThresholdPct: 0.05,

  // Fallback quando mancano previsioni meteo affidabili
  defaultIpotesi: {
    mese_prossimo: { v: [0, 0.02], nota: 'ipotesi: tendenza AM sopra la media' },
    trimestre: { v: [-0.02, 0.02], nota: 'ipotesi: nessuna previsione meteo affidabile' }
  },

  // Calcolo Cooling Degree Days (CDD) giornaliero per singola temperatura massima Tmax e soglia base
  dailyCdd(tmax, baseCdd) {
    return Math.max(tmax - baseCdd, 0);
  },

  // Stima variazione % volumi da delta CDD medio giornaliero e parametri sensibilita { min, max }
  estimateVolumeRange(dCddPerDay, sensibilita) {
    const minS = sensibilita && typeof sensibilita.min === 'number' ? sensibilita.min : 0;
    const maxS = sensibilita && typeof sensibilita.max === 'number' ? sensibilita.max : 0;
    return [minS * dCddPerDay / 100, maxS * dCddPerDay / 100];
  },

  // Prezzo medio stimato del mese corrente:
  // combina i giorni pubblicati (pubValues) con il prezzo forward mensile (fwPrice) sui giorni residui (nd - n)
  estimateCurrentMonthPrice(pubValues, nd, fwPrice) {
    const n = pubValues.length;
    const sum = pubValues.reduce((s, v) => s + v, 0);
    if (!n) return { v: null, n: 0, nd, fw: null, sum: 0 };
    if (n >= nd || fwPrice == null) {
      return { v: sum / n, n, nd, fw: null, sum };
    }
    return {
      v: (sum + fwPrice * (nd - n)) / nd,
      n,
      nd,
      fw: { v: fwPrice },
      sum
    };
  },

  // Prezzo effettivo pagato nella calcolatrice in base alla modalità ('no' | 'vol' | 'cap')
  effectivePrice({ mode, pct, marketPrice, prevYearPrice, forwardPrice }) {
    if (marketPrice == null) return null;
    if (mode === 'vol' && pct != null) {
      const pf = forwardPrice != null ? forwardPrice : prevYearPrice;
      if (pf != null) {
        return (pct / 100) * pf + (1 - pct / 100) * marketPrice;
      }
    }
    if (mode === 'cap' && pct != null && prevYearPrice != null) {
      return Math.min(marketPrice, prevYearPrice * (1 + pct / 100));
    }
    return marketPrice;
  },

  // Rischio su oscillazione di prezzo (0.1 * O di default)
  priceShockFactor: 0.1
};
