-- Arena Draft Deck Importer (EDH Randomizer)
-- Put this script on any object. Click its button: a panel opens only for you.
-- Paste a deck code (e.g. K7PQ2M) or a deck link (…/deck.html?code=K7PQ2M) and press Import.
-- Chat shortcut: type  !draft K7PQ2M
-- The deck spawns face down in front of your hand, the commander face up next to it,
-- and any Conspiracies (command zone, not part of the 60) beside the commander.

local API = 'https://edhrandomizer-api.vercel.app/api/draft/tts/'
local BACK = 'https://steamusercontent-a.akamaihd.net/ugc/1647720103762682461/35EF6E87970E2A5D6581E7D96A99F8A575B7A15F/'
local SEATS = {'White', 'Brown', 'Red', 'Orange', 'Yellow', 'Green', 'Teal', 'Blue', 'Purple', 'Pink', 'Black'}
local typed = {}      -- color -> what that player typed

function onLoad()
    self.createButton({
        click_function = 'openPanel', function_owner = self, label = 'Import\nArena Draft',
        position = {0, 0.6, 0}, width = 1100, height = 650, font_size = 170,
        color = {0.83, 0.69, 0.22}, font_color = {0.1, 0.1, 0.1},
        tooltip = 'Import a deck you drafted on edhrandomizer.github.io',
    })
    Wait.frames(addPanels, 60)     -- let the table's own UI load first
end

-- ---------- UI: one hidden panel per seat, each visible only to that seat ----------
local function panelId(color) return 'edhrArena_' .. color end

local function panelXml(color)
    local g = self.getGUID()
    local function text(id, value, size, fcolor)
        return {tag = 'Text', attributes = {id = id, text = value, fontSize = size, color = fcolor or '#FFFFFF', alignment = 'MiddleCenter'}}
    end
    return {
        tag = 'Panel',
        attributes = {id = panelId(color), visibility = color, active = 'false', width = 520, height = 260,
                      color = '#141a24', outline = '#d4af37', outlineSize = '2 -2', allowDragging = 'true',
                      returnToOriginalPositionWhenReleased = 'false', rectAlignment = 'MiddleCenter'},
        children = {{
            tag = 'VerticalLayout',
            attributes = {padding = '20 20 16 16', spacing = 10, childForceExpandHeight = 'false'},
            children = {
                {tag = 'HorizontalLayout', attributes = {preferredHeight = 40, spacing = 8}, children = {
                    {tag = 'Text', attributes = {text = 'Import Arena Draft deck', fontSize = 24, fontStyle = 'Bold', color = '#d4af37',
                                                 alignment = 'MiddleLeft', flexibleWidth = 1}},
                    {tag = 'Button', attributes = {onClick = g .. '/closePanel', text = 'X', fontSize = 20, preferredWidth = 40,
                                                   colors = '#444444|#666666|#888888|#444444', textColor = '#FFFFFF'}},
                }},
                {tag = 'InputField', attributes = {id = 'edhrArenaInput_' .. color, onValueChanged = g .. '/onTyped',
                                                   placeholder = 'Deck code or link', fontSize = 20, preferredHeight = 46,
                                                   colors = '#2a3140|#333b4d|#2a3140|#2a3140', textColor = '#FFFFFF'}},
                {tag = 'Button', attributes = {onClick = g .. '/onImport', text = 'Import deck', fontSize = 22, fontStyle = 'Bold',
                                               preferredHeight = 52, colors = '#2a7a2a|#3a9a3a|#4aba4a|#2a7a2a', textColor = '#FFFFFF'}},
                text('edhrArenaStatus_' .. color, 'Find the code on your finished deck page.', 15, '#9aa4b5'),
            },
        }},
    }
end

function addPanels()
    local xml = UI.getXmlTable() or {}
    local present = {}
    for _, node in ipairs(xml) do
        if node.attributes and node.attributes.id then present[node.attributes.id] = true end
    end
    local added = false
    for _, color in ipairs(SEATS) do
        if not present[panelId(color)] then table.insert(xml, panelXml(color)); added = true end
    end
    if added then UI.setXmlTable(xml) end
end

local function setStatus(color, msg, fcolor)
    UI.setAttribute('edhrArenaStatus_' .. color, 'text', msg)
    UI.setAttribute('edhrArenaStatus_' .. color, 'color', fcolor or '#9aa4b5')
end

function openPanel(_, color)
    if not Player[color] or not Player[color].seated then return end
    if UI.getAttribute(panelId(color), 'id') == nil then   -- something replaced the global UI: add ours back
        addPanels()
        Wait.frames(function() UI.show(panelId(color)) end, 10)
        return
    end
    UI.show(panelId(color))
end

function closePanel(player) UI.hide(panelId(player.color)) end

function onTyped(player, value) typed[player.color] = value end

function onImport(player)
    importFor(player.color, typed[player.color] or '')
end

-- Chat: !draft CODE
function onChat(message, player)
    local code = message:match('^%s*!draft%s+(.+)$')
    if code then importFor(player.color, code) end
end

-- ---------- import ----------
local function parseCode(input)
    input = tostring(input or '')
    local code = input:match('[?&]code=([%w]+)') or input:match('[?&]deck=([%w]+)')
    if not code then code = input:gsub('[^%w]', '') end
    return code:upper()
end

local function say(color, msg, rgb)
    setStatus(color, msg, rgb and ('#' .. rgb) or nil)
    if Player[color] and Player[color].seated then broadcastToColor('[Arena Draft] ' .. msg, color, {0.83, 0.69, 0.22}) end
end

function importFor(color, input)
    local code = parseCode(input)
    if #code < 4 then say(color, 'Paste a deck code or link first.', 'f0a13a'); return end
    if not Player[color] or not Player[color].seated then return end
    say(color, 'Loading deck ' .. code .. '…')
    WebRequest.get(API .. code, function(req)
        if req.is_error or (req.response_code and req.response_code >= 400) then
            local msg = 'Deck ' .. code .. ' not found (codes last 90 days).'
            if req.response_code ~= 404 then msg = 'Could not reach the server: ' .. tostring(req.error or req.response_code) end
            say(color, msg, 'ef5b5b'); return
        end
        local ok, deck = pcall(JSON.decode, req.text)
        if not ok or type(deck) ~= 'table' or not deck.cards then say(color, 'Unexpected reply from the server.', 'ef5b5b'); return end
        spawnDeck(color, deck)
        say(color, 'Imported ' .. (deck.commander and deck.commander.name or 'deck') .. ' (' .. tostring(deck.total) .. ' cards).', '46c08a')
        Wait.time(function() UI.hide(panelId(color)) end, 1.5)
    end)
end

local nextId = 1
local function cardObject(c)
    local id = nextId; nextId = nextId + 1
    local function one(name, face, cid, desc)
        return {
            Name = 'Card', Nickname = name, Description = desc or '', CardID = cid * 100,
            Transform = {posX = 0, posY = 0, posZ = 0, rotX = 0, rotY = 180, rotZ = 0, scaleX = 1, scaleY = 1, scaleZ = 1},
            CustomDeck = {[cid] = {FaceURL = face, BackURL = BACK, NumWidth = 1, NumHeight = 1, BackIsHidden = true, UniqueBack = false, Type = 0}},
        }
    end
    -- TTS can't load Scryfall's images directly any more; the wsrv.nl image proxy serves them
    -- in a form it can (the same thing other working loaders on this table use).
    local function clean(u)
        u = tostring(u or ''):gsub('%?.*$', '')
        if u == '' or u:find('wsrv.nl', 1, true) then return u end
        return 'https://wsrv.nl/?url=' .. u:gsub('[^%w%-%._~]', function(ch) return string.format('%%%02X', string.byte(ch)) end)
    end
    -- Names/descriptions in the MTG Deck Loader's format (name, type line, CMC + rules text), so the
    -- table's Easy Modules script recognises the card and gives double-faced cards their flip button.
    local faces = c.faces or {}
    local f1, f2 = faces[1] or {}, faces[2] or {}
    local front = one(f1.name or c.name, clean(c.image), id, f1.description)
    if c.imageBack and c.imageBack ~= '' then           -- double-faced: second state is the back face
        local bid = nextId; nextId = nextId + 1
        local backName = f2.name or c.name:match('//%s*(.+)$') or c.name
        front.States = {[2] = one(backName, clean(c.imageBack), bid, f2.description)}
    end
    return front, id
end

local function deckObject(cards, name)
    local data = {
        Name = 'Deck', Nickname = name, DeckIDs = {}, CustomDeck = {}, ContainedObjects = {},
        Transform = {posX = 0, posY = 0, posZ = 0, rotX = 0, rotY = 180, rotZ = 180, scaleX = 1, scaleY = 1, scaleZ = 1},
    }
    for _, c in ipairs(cards) do
        for _ = 1, (c.count or 1) do
            local obj = cardObject(c)
            table.insert(data.ContainedObjects, obj)
            table.insert(data.DeckIDs, obj.CardID)
            for k, v in pairs(obj.CustomDeck) do data.CustomDeck[k] = v end
        end
    end
    return data
end

function spawnDeck(color, deck)
    nextId = 1
    local hand = Player[color].getHandTransform(1)
    if not hand then say(color, "Your seat has no hand zone to spawn by.", "ef5b5b"); return end
    local pos, fwd, right = hand.position, hand.forward, hand.right
    local yaw = hand.rotation.y
    local function at(f, r) return {pos.x + fwd.x * f + right.x * r, (pos.y or 1) + 2, pos.z + fwd.z * f + right.z * r} end

    local library = deckObject(deck.cards, (deck.player or color) .. "'s Arena Draft deck (" .. deck.code .. ')')
    spawnObjectData({data = library, position = at(6, -3), rotation = {0, yaw, 180}})

    if deck.commander then
        local cmd = cardObject(deck.commander)
        spawnObjectData({data = cmd, position = at(6, 0), rotation = {0, yaw, 0}})
    end
    for i, c in ipairs(deck.commandZone or {}) do
        local obj = cardObject(c)
        spawnObjectData({data = obj, position = at(6, 2.6 * i), rotation = {0, yaw, 0}})
    end
end
