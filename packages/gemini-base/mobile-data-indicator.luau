--!nonstrict
-- Bar indicator for mobile data. The gemini-modem service writes the state file; nothing here
-- talks to the modem. Without the file there is no modem, and no icon.
local STATE = "/run/gemini/mobile-data.json"

-- on_surface is the bar's own icon color.
local LOOKS = {
  off = { glyph = "antenna-bars-off", color = "on_surface_variant", text = "off" },
  connecting = { glyph = "antenna-bars-1", color = "on_surface_variant", text = "connecting" },
  connected = { glyph = "antenna-bars-1", color = "on_surface", text = "connected" },
  failed = { glyph = "antenna-bars-off", color = "error", text = "not connected" },
  ["no-sim"] = { glyph = "antenna-bars-off", color = "error", text = "no SIM" },
  choose = { glyph = "device-sim", color = "error", text = "choose a connection" },
}

local function render()
  local content = noctalia.readFile(STATE)
  local state = if content then noctalia.json.decode(content) else nil
  local look = if type(state) == "table" then LOOKS[state.state] else nil
  if not look then
    barWidget.setVisible(false)
    return
  end
  local glyph = look.glyph
  if state.state == "connected" and type(state.bars) == "number" then
    glyph = `antenna-bars-{math.clamp(math.floor(state.bars), 1, 5)}`
  end
  local name = if type(state.operator) == "string" and state.operator ~= "" then state.operator else "Mobile data"
  barWidget.setGlyph(glyph)
  barWidget.setGlyphColor(look.color)
  barWidget.setTooltip(`{name}: {look.text}`)
  barWidget.setVisible(true)
end

function update()
  noctalia.setUpdateInterval(2000)
  render()
end

function onClick()
  -- Without a callback: with one, Noctalia ends the command after 5 seconds. A second window
  -- ends at once by itself, so the page is only open one time.
  if not noctalia.runAsync({ "foot", "--app-id=gemini-mobile-data", "gemini", "modem", "setup" }) then
    noctalia.notify("Mobile data", "The page could not be opened.")
  end
end

render()
