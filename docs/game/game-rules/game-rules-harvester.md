<!-- source: https://game.code.florent.vc/docs/game-rules-harvester -->

# Harvester

## Overview

**Harvesters** are buildings that generate passive titanium income. A Builder Bot constructs a Harvester on an `ORE_TITANIUM` tile, and from then on it periodically outputs titanium to an adjacent building without any further action from your bots. Harvesters are buildings, not units — they don't count toward the 50-unit cap and consume no CPU time.

## Stats

Property| Value  
---|---  
HP| 30  
Base cost| 20 Ti (scales +5% per Harvester built)  
Output| 10 Ti every 4 rounds  
Blocks movement| Yes  
Blocks LOS| No  
  
## Output behavior

Every 4 rounds, a Harvester outputs one stack (10 Ti) to an adjacent building, prioritizing whichever of its 4 cardinal output directions was used **least recently** — the same round-robin pattern used by Splitters. The first output happens immediately on the round the Harvester is built, not after waiting a full 4 rounds.

## Building

Harvesters can only be built on `ORE_TITANIUM` tiles:
    
    
    if ct.get_tile_env(pos) == Environment.ORE_TITANIUM:
        if ct.can_build_harvester(pos):
            ct.build_harvester(pos)

## Notes

  * Harvesters are buildings, not units — they don't count toward the 50-unit cap.
  * They have no move or action cooldown of their own; their output timer runs independently of your bots' CPU budget.
  * Use `ct.destroy()` to remove a Harvester you no longer need, same as a Conveyor or Splitter.


