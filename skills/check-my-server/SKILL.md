---
name: Check my server
description: Checks the load, memory, disk space and containers of your server and reports what needs attention.
version: 1
triggers: ["check my server"]
requires: [system_server]
---
Start with whatever needs attention: a disk over 85% full, little free memory, or a container that is not running.
If nothing does, say so in one line.
