<!-- source: https://game.code.florent.vc/docs/game-rules-turrets -->

# Turrets

Turrets are stationary combat buildings constructed by Builder Bots. Like every other unit, each turret runs its own instance of your bot code once per round.

Gunners and Sentinels fire from your team's **global ammunition balance** — each shot deducts its ammo cost (2 for a Gunner, 10 for a Sentinel) directly from the shared pool. Turrets hold no ammo themselves, don't accept resources from conveyors, and never need feeding. Ammunition is produced at the [Core](/docs/game-rules-core) by converting titanium 1:1 with `convert_ammo()`; any unit can check the balance with `ct.get_global_ammo()`. Launchers use no ammo.

Gunners have a **facing direction** set at build time and adjustable with `ct.rotate()` — Sentinels also face a fixed direction set at build time, but cannot rotate afterward. The Launcher has no facing direction at all.

## Gunner

A rapid-firing turret that fires a narrow forward ray.

Property| Value  
---|---  
HP| 40  
Cost| 10 Ti  
Damage| 10  
Ammo per shot| 2  
Fire pattern| Forward ray (single tile width)  
Reload| 1 round  
Vision / attack radius²| 13  
  
The line stops at the first targetable tile (a builder bot or a building) in its facing direction; empty tiles don't block it, but walls do (and aren't themselves targetable). It is cheap and effective at controlling corridors, and is the only turret that can rotate after being built.

## Sentinel

A defensive turret that fires a long, obstacle-piercing line.

Property| Value  
---|---  
HP| 30  
Cost| 30 Ti  
Damage| 18  
Ammo per shot| 10  
Fire pattern| Single-tile-wide straight facing line (same width as Gunner, but longer and unblockable)  
Reload| 3 rounds  
Vision / attack radius²| 32  
  
Sentinels hit a single tile-wide line along their facing direction, just like a Gunner's shot — but the line reaches much further (vision/attack r²=32 vs. Gunner's 13) and, unlike a Gunner's, is never blocked by walls or units in the way. They're expensive per shot and slow to reload, but excel at reaching deep into a lane the enemy thinks is safe. Facing is fixed at build time; Sentinels cannot rotate.

## Launcher

A utility turret that picks up and throws Builder Bots.

Property| Value  
---|---  
HP| 30  
Cost| 20 Ti  
Action| Picks up an adjacent (including diagonal) Builder Bot from **either team** and throws it to any bot-passable tile in range  
Pickup radius²| 2 (adjacent, incl. diagonal)  
Throw radius²| 26 (measured from the Launcher, not the bot)  
Reload| 1 round  
  
The Launcher does not deal direct damage and needs no ammo. Its value is rapid redeployment — it can throw a Builder Bot up to `sqrt(26)` tiles away in one action, enabling surprise attacks or fast base expansion. It works on Builder Bots from **either team** : as well as moving your own bots, you can grab an enemy bot that wanders adjacent and fling it somewhere harmless. It has no facing direction and cannot rotate.

## Rotating turrets

Only the **Gunner** can rotate after placement:
    
    
    if ct.can_rotate(Direction.WEST):
        ct.rotate(Direction.WEST)

Rotation costs exactly 10 Ti and triggers a 1-round action cooldown. Sentinels and Launchers have no `rotate()` — their orientation (or lack of one) is fixed for their lifetime.
