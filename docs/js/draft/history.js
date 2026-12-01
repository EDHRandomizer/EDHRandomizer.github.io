// Decks you've finished, remembered in this browser (no accounts), newest first.
const KEY = 'edh_deck_history';
const MAX = 40;

export function deckHistory() {
    try {
        const list = JSON.parse(localStorage.getItem(KEY) || '[]');
        return Array.isArray(list) ? list : [];
    } catch {
        return [];
    }
}

/** Remember a finished deck (called whenever the draft shows your final deck; updates in place). */
export function rememberDeck(deck) {
    if (!deck?.code || !deck.commander) return;
    const entry = {
        code: deck.code,
        commander: deck.commander.name,
        art: deck.commander.artCrop || deck.commander.image || '',
        colors: deck.commander.colorIdentity || [],
        cards: 1 + (deck.cards || []).length + Object.values(deck.basics || {}).reduce((a, b) => a + b, 0),
        at: Math.round((deck.createdAt || Date.now() / 1000) * 1000),
    };
    const list = deckHistory().filter((d) => d.code !== entry.code);
    list.unshift(entry);
    try { localStorage.setItem(KEY, JSON.stringify(list.slice(0, MAX))); } catch { /* storage full or blocked */ }
}

export function forgetDeck(code) {
    try { localStorage.setItem(KEY, JSON.stringify(deckHistory().filter((d) => d.code !== code))); } catch { /* ignore */ }
}
