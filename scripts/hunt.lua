-- shiny-hunter: per-instance Lua script.
-- Loaded by mGBA via `--script` (mGBA 0.11+). Reads instance config from env.
--
-- Per-iteration flow:
--   walking -> alternate L/R every 16 frames with B held
--   detect: gBattleTypeFlags != 0 AND PID stable across >=2 frames AND PID != 0
--   shiny  -> write found.txt, freeze
--   miss   -> emu:loadStateSlot(1), idle math.random(1,60) frames, resume

local INSTANCE_ID  = tonumber(os.getenv("SHINY_INSTANCE_ID") or "0")
local INSTANCE_DIR = os.getenv("SHINY_INSTANCE_DIR") or "."
local GAME         = os.getenv("SHINY_GAME") or "emerald"

math.randomseed(os.time() + INSTANCE_ID * 7919)

local OFFSETS = {
    emerald   = { party = 0x02024744, battle_flags = 0x02022FEC },
    ruby      = { party = 0x030045C0, battle_flags = 0x020239F8 },
    sapphire  = { party = 0x030045C0, battle_flags = 0x020239F8 },
    firered   = { party = 0x0202402C, battle_flags = 0x02022B4C },
    leafgreen = { party = 0x0202402C, battle_flags = 0x02022B4C },
}
local GO = OFFSETS[GAME]
if not GO then error("hunt.lua: unknown game " .. tostring(GAME)) end

-- mGBA's Lua surface does not expose GBA key constants; use raw bit indices.
local KEY_A, KEY_B = 1 << 0, 1 << 1
local KEY_RIGHT, KEY_LEFT = 1 << 4, 1 << 5

local SHINY_THRESHOLD = 8
local STUCK_TIMEOUT_S = 60

local events_path    = INSTANCE_DIR .. "/events.log"
local found_path     = INSTANCE_DIR .. "/found.txt"
local heartbeat_path = INSTANCE_DIR .. "/heartbeat"

local function append_line(path, line)
    local f = io.open(path, "a")
    if f then f:write(line, "\n"); f:close() end
end

local function write_file(path, content)
    local f = io.open(path, "w")
    if f then f:write(content); f:close() end
end

local state            = "walking"
local stable_pid       = 0
local stable_count     = 0
local idle_frames      = 0
local walk_frame       = 0
local total_encounters = 0
local last_encounter_s = os.time()
local last_heartbeat_s = 0

local function compute_shiny(pid, otid)
    local tid      = otid & 0xFFFF
    local sid      = (otid >> 16) & 0xFFFF
    local pid_low  = pid & 0xFFFF
    local pid_high = (pid >> 16) & 0xFFFF
    return (tid ~ sid ~ pid_low ~ pid_high) < SHINY_THRESHOLD
end

local function walk_keys(frame)
    local lr = (math.floor(frame / 16) % 2 == 0) and KEY_LEFT or KEY_RIGHT
    return KEY_B | lr
end

local function on_frame()
    local now = os.time()

    if now ~= last_heartbeat_s then
        write_file(heartbeat_path, tostring(now))
        last_heartbeat_s = now
    end

    if state == "won" or state == "stuck" then
        emu:setKeys(0)
        return
    end

    if state == "walking" and (now - last_encounter_s) > STUCK_TIMEOUT_S then
        append_line(events_path, string.format("STUCK %d", now))
        emu:setKeys(0)
        state = "stuck"
        return
    end

    if state == "post_reset_idle" then
        emu:setKeys(0)
        idle_frames = idle_frames - 1
        if idle_frames <= 0 then
            state         = "walking"
            walk_frame    = 0
            stable_pid    = 0
            stable_count  = 0
        end
        return
    end

    -- state == "walking"
    local in_battle = emu:read32(GO.battle_flags) ~= 0
    local pid       = emu:read32(GO.party)
    local otid      = emu:read32(GO.party + 4)

    if in_battle and pid ~= 0 then
        if pid == stable_pid then
            stable_count = stable_count + 1
        else
            stable_pid   = pid
            stable_count = 1
        end

        if stable_count >= 2 then
            total_encounters   = total_encounters + 1
            last_encounter_s   = now
            append_line(events_path, string.format("encounter %d %08x", now, pid))

            if compute_shiny(pid, otid) then
                write_file(found_path,
                    string.format("SHINY %08x %08x %d\n", pid, otid, now))
                emu:setKeys(0)
                state = "won"
                return
            end

            emu:loadStateSlot(1)
            idle_frames = math.random(1, 60)
            state       = "post_reset_idle"
            return
        end
    else
        stable_pid   = 0
        stable_count = 0
    end

    walk_frame = walk_frame + 1
    emu:setKeys(walk_keys(walk_frame))
end

callbacks:add("frame", on_frame)
append_line(events_path, string.format("BOOT %d instance=%d game=%s",
    os.time(), INSTANCE_ID, GAME))
