---
name: Research a topic
description: Searches the web for a topic, writes a short summary and saves it as a note.
version: 1
triggers: ["research a topic"]
requires: [web_search, notes]
parameters:
  - {name: topic, description: what to look up, required: true}
  - {name: results, description: how many search results to read, default: 5}
---
Say how many results the summary is based on. Do not add facts that are not in the results.
