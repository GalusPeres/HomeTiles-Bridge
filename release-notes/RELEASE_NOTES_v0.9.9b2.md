# HomeTiles Bridge v0.9.9b2 (beta)

A sensor tile no longer stops following its sensor when several panels are paired. Works with firmware v0.9.8.

## Changes

- **Live values for every panel.** Several panels share one state per entity, so only one Bridge entry sends it. That was the first entry that sent it after Home Assistant started, even if its own panel later declared that it does not use the entity. That entry then stopped watching the entity but kept the job, and nobody sent its changes any more. Another panel kept the old value on its tile, mostly noticed on temperatures, and got the right one only after a restart, then lost it again. Now the job moves to an entry that still watches the entity.
- From b1: the configuration's values are read right before it is sent, so they can never overwrite a newer value.

## Update Notes

Beta: install through HACS with "Show beta versions".

## Validation

Automated tests passed (1019), with a new test that replays the hand-over. Not yet checked in the maintainer's Home Assistant or on a panel.
