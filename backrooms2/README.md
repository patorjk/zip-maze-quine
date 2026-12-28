# Backrooms 2

This is a zip file maze creation script created by Claude after being given Russ Cox's [write-up](https://research.swtch.com/zip) on zip quines and Ruben Van Mello's [research paper](https://www.mdpi.com/2076-3417/14/21/9797). 

## Try it

Download [`backrooms2.zip`](backrooms2.zip) and start unzipping. 

## Build your own

Requires Python 3.8 or later.

```sh
python3 make_maze.py                                  # layout.json + exit.jpg -> maze.zip
python3 make_maze.py my_layout.json -i photo.jpg -o my_maze.zip
python3 verify_maze.py maze.zip layout.json exit.jpg  # walk every door and check it
```

Whatever image you pass with `-i`, it is named `exit.jpg` inside the maze.

### The layout file

```json
{
  "start": "entrance",
  "rooms": {
    "entrance": {"doors": {"left": "pit", "right": "hall"}},
    "pit":      {"doors": {"left": "pit", "right": "entrance"}},
    "hall":     {"doors": {"left": "entrance", "right": "vault"}},
    "vault":    {"image": true}
  }
}
```

- Each entry under `rooms` is a room. `doors` maps a door name to the room it
  leads to. The door `left` shows up as `left.zip`.
- Door names are free, and a room can have any number of doors.
- A loop is a door that points at an earlier room, or at its own room.
- One room must have `"image": true`. That is where `exit.jpg` appears.
- A room can also carry small text files: `"files": {"sign.txt": "a hint"}`.
- Room names are labels for the layout only. Players never see them.

### Limits

- **Image size.** DEFLATE can only copy from the last 32 KiB of output, and the
  image has to fit inside that window along with the door table. With the
  sample layout the image can be about 25 KB. Each extra distinct door costs
  roughly 600 bytes of that.
- **Maze size.** The same window limits the number of doors. A 7-room,
  14-door maze fits comfortably; a 13-room, 36-door one does not. The script
  says by how much if a maze does not fit.
- **File size.** Every room is roughly (number of distinct doors) x (image
  size + overhead), because every door carries a copy of the image.

## How it works

A zip file can't literally contain a file that contains it, so each door holds
a short program that rebuilds the room it leads to.

1. **Every room is the same blob with a different table of contents.** A zip
   reader starts at the central directory at the end of the file and ignores
   any bytes the directory doesn't point to. The blob holds every door in the
   maze; each room's directory picks out its own two.
2. **Every door is the same program with a different last step.** A door's
   DEFLATE stream rebuilds the blob, then appends the directory of its target
   room. Loops need no special handling: a door "back to the entrance" is just
   a door whose last step writes the entrance's directory.
3. **The program prints itself.** The blob contains the program once per door,
   so the program has to output its own bytes. It does that once with Russ
   Cox's technique (literal and repeat instructions arranged so the output
   catches up with the stream producing it), then makes the remaining copies
   with ordinary LZ77 back-references.
4. **The checksums are solved, not searched.** Each door stores the CRC-32 of
   its target room, and every room contains every door, so all the checksums
   depend on each other. CRC-32 is affine over GF(2), so this is a linear
   system, solved with Gaussian elimination.

The docstring at the top of `make_maze.py` has more detail.

## Known weaknesses

- Extractors that read a zip front to back instead of using the central
  directory will see every door in the maze at once, and the image.
- The image bytes are present in every room, so `binwalk` or a hex editor
  finds the exit immediately. The maze is a puzzle, not a vault.
- Tools that unzip recursively (some antivirus scanners) may flag the file as
  a zip bomb or never finish.

## Credits and prior work

This project combines existing ideas. As far as I could find, the combination
(different doors leading to different rooms, with cycles) is new, but I have
not done an exhaustive search. If you know of earlier work, please open an
issue.

- **Russ Cox**, [Zip Files All The Way Down](https://research.swtch.com/zip)
  (2010): the self-reproducing DEFLATE stream.
- **Ruben Van Mello and Pieter Audenaert**,
  [A Generator for Recursive Zip Files](https://www.mdpi.com/2076-3417/14/21/9797)
  (2024): quines with extra files, two-file loops, and the suggestion that
  arbitrary graphs might be possible.
- **LuxXx**, [ZIP Quine Bomb](https://gist.github.com/LuxXx/fc8d41c3dc2f35e83be4732191d6b3d9)
  (2026): a fan-out quine, and solving the quine CRC with linear algebra. A
  comment on that gist by NateChoe1 proposes cloning the first self-copy with
  repeat blocks, which is what step 3 above does.
- **David Fifield**, [A better zip bomb](https://www.bamsoftware.com/hacks/zipbomb/)
  (2019): sharing one kernel of data between many zip members.

## How this was made

The idea for the maze and the direction of the project are mine. The code in
this repository was written by Claude (Anthropic's AI model, Claude Fable 5.2)
in a conversation where I supplied the two articles above and asked whether a
maze like this was possible. Claude also wrote the first draft of this README (note from Pat: only light editing was done for this README).
I have run and tested the code but did not write it by hand.

## License

[MIT](LICENSE)
