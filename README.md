# identify_3mf

Shows which slicer (or CAD program) last saved a `.3mf` file.

Needs only Python 3, no extra packages.

```
./identify_3mf.py file.3mf          # program and version
./identify_3mf.py -v file.3mf       # also show the evidence
./identify_3mf.py some/folder       # all 3mf files in it, recursively
./identify_3mf.py --summary folder  # count files per program
./identify_3mf.py --json folder     # machine-readable output
```

## What it recognises

- **Slicers:** Bambu Studio, OrcaSlicer, Snapmaker Orca, PrusaSlicer,
  SuperSlicer, QIDISlicer, QIDI Studio, Cura, Creality Print, ElegooSlicer,
  and any other program that writes its name in the file.
- **CAD programs:** Onshape, and by file style Autodesk Fusion, Shapr3D and
  Microsoft 3D Builder. The ones recognised by style are marked "(probably)",
  since the files do not name the program.

OrcaSlicer and older Snapmaker Orca versions save files that claim to come from
Bambu Studio. The program detects this and shows the real slicer.

## Limits

- It shows the program that *last saved* the file, not where the model was
  first made.
- QIDI Studio detection is based on its source code and has not been tested on
  real files.
