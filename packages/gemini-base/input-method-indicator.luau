--!nonstrict
-- Bar indicator for the input method: あ while it types Japanese, A while it types letters.
-- ime-watch writes a line when that changes; nothing here asks for it. Without fcitx5 running
-- there is no icon.

-- on_surface is the bar's own icon color.
local LOOKS = {
  on = { label = "あ", color = "on_surface", text = "Japanese" },
  off = { label = "A", color = "on_surface_variant", text = "letters" },
}

local function show(state)
  local look = LOOKS[state]
  if not look then
    barWidget.setVisible(false)
    return
  end
  barWidget.setText(look.label)
  barWidget.setColor(look.color)
  barWidget.setTooltip(`Input method: {look.text}`)
  barWidget.setVisible(true)
end

function onClick()
  -- The icon follows from ime-watch, so it shows what really happened.
  noctalia.runAsync({ "fcitx5-remote", "-t" })
end

show("none")
noctalia.runStream("exec /usr/lib/gemini/ime-watch", show)
