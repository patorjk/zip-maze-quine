#!/usr/bin/env python3
"""verify_maze.py maze.zip layout.json exit.jpg
Walks the maze with Python's zipfile (CRC-checked), entirely in memory."""
import io, json, random, sys, zipfile, hashlib

maze, layout, treasure = sys.argv[1:4]
layout = json.load(open(layout)); rooms = layout["rooms"]
treasure = open(treasure, "rb").read()
tname = layout.get("image_name", layout.get("treasure_name", "exit.jpg"))
for spec in rooms.values():
    if spec.get("image"): spec["treasure"] = True

def enter(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    assert z.testzip() is None
    return z

# 1. breadth-first: every room reached must have exactly the doors the layout says,
#    and each room must always be the same bytes no matter how you got there.
seen = {}; queue = [(layout["start"], open(maze, "rb").read())]; edges = 0
while queue:
    room, data = queue.pop()
    h = hashlib.sha256(data).hexdigest()
    if room in seen: assert seen[room] == h, f"{room} differs by path"; continue
    seen[room] = h
    z = enter(data); spec = rooms[room]
    want = {d + ".zip" for d in spec.get("doors", {})} | set(spec.get("files", {}))
    if spec.get("treasure"): want.add(tname)
    assert set(z.namelist()) == want, (room, z.namelist())
    if spec.get("treasure"): assert z.read(tname) == treasure
    for d, target in spec.get("doors", {}).items():
        queue.append((target, z.read(d + ".zip"))); edges += 1
assert set(seen) == set(rooms), "unreachable rooms: %s" % (set(rooms) - set(seen))
print(f"ok: {len(seen)} rooms, {edges} doors, all consistent; {len(set(seen.values()))} distinct files")

# 2. a long random walk, to show it really never bottoms out
random.seed(1); room = layout["start"]; data = open(maze, "rb").read(); steps = 0
while steps < 2000:
    doors = rooms[room].get("doors", {})
    if not doors: room = layout["start"]; data = open(maze, "rb").read(); continue
    d = random.choice(list(doors)); data = enter(data).read(d + ".zip"); room = doors[d]; steps += 1
    assert hashlib.sha256(data).hexdigest() == seen[room]
print(f"ok: random walk of {steps} doors")
