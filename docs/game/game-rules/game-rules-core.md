<!-- source: https://game.code.florent.vc/docs/game-rules-core -->

# Core

## Overview

The **Core** is a large, stationary base unit. Each team begins the match with exactly one Core placed on the map. It cannot be moved or rebuilt — if it is destroyed, the match is immediately lost.

## Stats

Property| Value  
---|---  
HP| 500  
Footprint| 2×2 tiles  
Vision radius²| 36  
Spawn range²| 2 (adjacent ring, including diagonals)  
  
## Abilities

### Spawn Builder Bot

The Core can spawn a Builder Bot on any passable tile within its spawn range — a tile orthogonally or diagonally adjacent to its 2×2 footprint (not the footprint itself).
    
    
    if etype == EntityType.CORE:
        for pos in ct.get_nearby_tiles(dist_sq=2):
            if ct.can_spawn(pos):
                ct.spawn_builder(pos)
                break

Spawning costs titanium (see `ct.get_builder_bot_cost()`). The new bot becomes active in the same round it is spawned.

### Convert ammunition

The Core converts your team's titanium into **ammunition** at a 1:1 rate. Turrets fire directly from this shared ammo balance — see [Turrets](/docs/game-rules-turrets).
    
    
    if etype == EntityType.CORE:
        if ct.get_global_ammo() < 20 and ct.can_convert_ammo(10):
            ct.convert_ammo(10)

  * `convert_ammo(amount)` moves `amount` titanium from your team balance into ammunition; `can_convert_ammo(amount)` is the legality check.
  * At most **one conversion per team per turn**.
  * Converted ammunition is usable the **same turn**.
  * Converting does **not** use the Core's action cooldown — it never costs you a spawn.
  * Teams start with **0 ammunition** , and there is no passive ammo income — conversion is the only source.



## Notes

  * The Core **counts toward** the 50-unit cap, like every other unit.
  * The Core has no movement or attack actions — its active abilities are spawning Builder Bots and converting ammunition.
  * Passive income (10 titanium every 4 rounds) is granted to each team directly and isn't tied to the Core or any other unit.


