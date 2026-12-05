// Commander Draft icon set: small line icons drawn on a 24px grid, colored by currentColor.
// Used everywhere the site used to show emoji (perks, special rounds, buttons, labels).

const PATHS = {
    // interface
    check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    close: '<path d="M6 6l12 12M18 6L6 18"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    timer: '<circle cx="12" cy="13" r="7.5"/><path d="M12 9v4l2.5 2M9.5 2.5h5"/>',
    sound: '<path d="M4 9v6h4l5 4V5L8 9H4z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12"/>',
    mute: '<path d="M4 9v6h4l5 4V5L8 9H4z"/><path d="M17 9.5l5 5M22 9.5l-5 5"/>',
    bulb: '<path d="M9 18h6M10 21h4"/><path d="M12 3a6 6 0 0 0-3.6 10.8c.7.5 1.1 1.3 1.1 2.1v.1h5v-.1c0-.8.4-1.6 1.1-2.1A6 6 0 0 0 12 3z"/>',
    scissors: '<circle cx="6" cy="7" r="2.6"/><circle cx="6" cy="17" r="2.6"/><path d="M8.2 8.4L20 18M8.2 15.6L20 6"/>',
    copy: '<rect x="8.5" y="8.5" width="11.5" height="11.5" rx="2"/><path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5"/>',
    link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    download: '<path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
    dice: '<rect x="4" y="4" width="16" height="16" rx="3.5"/><circle cx="9" cy="9" r="1.1" fill="currentColor" stroke="none"/><circle cx="15" cy="15" r="1.1" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.1" fill="currentColor" stroke="none"/>',
    crown: '<path d="M3.5 8l4.5 4L12 5l4 7 4.5-4-2 10.5h-13z"/><path d="M6 21h12"/>',
    cards: '<rect x="8" y="3.5" width="11" height="15" rx="2"/><path d="M5 7.5V18a2.5 2.5 0 0 0 2.5 2.5H15"/>',
    wrench: '<path d="M14.5 6.5a4.5 4.5 0 0 0 5.6 5.6L21 11a6 6 0 0 1-7.8 3.9l-6 6a2.1 2.1 0 0 1-3-3l6-6A6 6 0 0 1 14.1 4l-1.1 1z"/>',
    // perks
    compass: '<circle cx="12" cy="12" r="9"/><path d="M15.5 8.5L13.2 13.2 8.5 15.5l2.3-4.7z"/>',
    map: '<path d="M9 4L3.5 6v14L9 18l6 2 5.5-2V4L15 6z"/><path d="M9 4v14M15 6v14"/>',
    refresh: '<path d="M20 12a8 8 0 1 1-2.3-5.7"/><path d="M20 4.5V9h-4.5"/>',
    layers: '<path d="M12 3.5L3 8l9 4.5L21 8z"/><path d="M3 12.5l9 4.5 9-4.5M3 16.5l9 4.5 9-4.5"/>',
    two: '<rect x="2.5" y="5" width="8.5" height="14" rx="1.6"/><rect x="13" y="5" width="8.5" height="14" rx="1.6"/>',
    eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    trend: '<path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    flame: '<path d="M12 21c-3.9 0-6.5-2.6-6.5-6.2 0-3.7 2.8-5.6 3.7-9.3 2.5 1.4 3.6 3.7 3.7 5.5 1-.7 1.6-1.9 1.8-3.2 2 1.7 3.8 4.2 3.8 7 0 3.5-2.6 6.2-6.5 6.2z"/>',
    palette: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="7" r="1.4" fill="currentColor" stroke="none"/><circle cx="16.8" cy="10.5" r="1.4" fill="currentColor" stroke="none"/><circle cx="15" cy="16" r="1.4" fill="currentColor" stroke="none"/><circle cx="9" cy="16" r="1.4" fill="currentColor" stroke="none"/><circle cx="7.2" cy="10.5" r="1.4" fill="currentColor" stroke="none"/>',
    'cards-plus': '<rect x="4" y="3.5" width="11" height="15" rx="2"/><path d="M19 10v8M15 14h8"/>',
    // special rounds
    spark: '<path d="M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6L4.5 10.5l5.6-1.9z"/><path d="M19 17v4M17 19h4"/>',
    target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.2" fill="currentColor"/>',
    shield: '<path d="M12 3l7.5 3v6c0 4.6-3.1 7.7-7.5 9-4.4-1.3-7.5-4.4-7.5-9V6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/>',
    hash: '<path d="M5 9h15M4 15h15M10.5 4L8.5 20M15.5 4l-2 16"/>',
    pin: '<path d="M12 21v-6M8 3.5h8M9.5 3.5v5L6 13h12l-3.5-4.5v-5"/>',
    nodes: '<circle cx="6" cy="6.5" r="2.5"/><circle cx="18" cy="6.5" r="2.5"/><circle cx="12" cy="18" r="2.5"/><path d="M8.5 6.5h7M7.3 8.7l3.4 7M16.7 8.7l-3.4 7"/>',
    mountain: '<path d="M2.5 20l7-12 4 6.5 2.5-4L21.5 20z"/><path d="M8 10.5l1.5 1.5 1.5-1.5"/>',
    moon: '<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>',
    coin: '<circle cx="12" cy="12" r="9"/><path d="M14.6 9.4c-.5-.9-1.5-1.4-2.6-1.4-1.4 0-2.6.8-2.6 2s1.1 1.7 2.6 2 2.6.9 2.6 2.1-1.2 2-2.6 2c-1.1 0-2.1-.5-2.6-1.4M12 6.3V8M12 16v1.7"/>',
    'eye-off': '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/><path d="M4 4l16 16"/>',
    flask: '<path d="M9 3h6M10 3v6.2L4.8 18a2 2 0 0 0 1.7 3h11a2 2 0 0 0 1.7-3L14 9.2V3"/><path d="M7.4 15h9.2"/>',
    smile: '<circle cx="12" cy="12" r="9"/><path d="M8.5 14.5c1.8 2 5.2 2 7 0"/><circle cx="9" cy="10" r="1" fill="currentColor" stroke="none"/><circle cx="15" cy="10" r="1" fill="currentColor" stroke="none"/>',
    bolt: '<path d="M13 2.5L4.5 14H11l-1 7.5L19.5 10H13z"/>',
    doc: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h3"/>',
    mask: '<path d="M3 8.5c3.5-2 14.5-2 18 0 0 5.2-2.8 8.5-5.8 8.5-1.6 0-2.3-1.6-3.2-1.6s-1.6 1.6-3.2 1.6C5.8 17 3 13.7 3 8.5z"/><path d="M7 11c.8-.7 2.2-.7 3 0M14 11c.8-.7 2.2-.7 3 0"/>',
    star: '<path d="M12 3l2.7 5.6 6.1.8-4.5 4.2 1.2 6.1L12 16.8l-5.5 2.9 1.2-6.1-4.5-4.2 6.1-.8z"/>',
    ban: '<circle cx="12" cy="12" r="9"/><path d="M5.6 5.6l12.8 12.8"/>',
    flag: '<path d="M5 21V4M5 4h12l-2.5 4.5L17 13H5"/>',
    gem: '<path d="M6 4h12l3 5-9 11L3 9z"/><path d="M3 9h18M9 4l3 16M15 4l-3 16"/>',
};

const SPECIAL = {
    new_cards: 'spark', refined: 'target', essentials: 'shield', mana_value: 'hash', commander_staples: 'pin',
    high_synergy: 'nodes', hidden_gems: 'gem', premium_lands: 'mountain', mdfc_lands: 'moon', expensive: 'coin', blind: 'eye-off',
    scangtech: 'wrench', jptech: 'flask', silver_border: 'smile', wincons: 'crown', speed: 'bolt', test_cards: 'doc',
    conspiracy: 'mask', gamechangers: 'star', banned: 'ban', final: 'flag',
};

const PERK_TYPE = {
    commander_popularity: 'trend', salty_commander: 'flame', color_filter: 'palette', commander_choices: 'cards-plus',
    draft_archetype: 'compass', draft_reroll: 'refresh', draft_double_pick: 'two', draft_take_all: 'layers', draft_scout: 'eye',
};
const PERK_ID = [
    [/^popular/, 'trend'], [/^salty/, 'flame'], [/^color_/, 'palette'], [/^extra_choice/, 'cards-plus'],
    [/^archetype_mastery/, 'map'], [/^archetype/, 'compass'], [/^mulligan/, 'refresh'], [/^double_pick/, 'two'],
    [/^greedy/, 'layers'], [/^scout/, 'eye'],
];

/** SVG markup for an icon (for template strings). */
export function iconSvg(name, size = 16, cls = '') {
    return `<svg class="ic${cls ? ` ${cls}` : ''}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${PATHS[name] || PATHS.spark}</svg>`;
}

/** The icon as a DOM node. */
export function icon(name, size = 16, cls = '') {
    const t = document.createElement('template');
    t.innerHTML = iconSvg(name, size, cls);
    return t.content.firstChild;
}

export const specialIconName = (sp) => SPECIAL[sp?.key] || 'spark';
export const perkIconName = (perk) => PERK_TYPE[perk?.type] || PERK_ID.find(([re]) => re.test(perk?.id || ''))?.[1] || 'spark';
export const specialIcon = (sp, size = 16) => iconSvg(specialIconName(sp), size);
export const perkIcon = (perk, size = 16) => icon(perkIconName(perk), size);
