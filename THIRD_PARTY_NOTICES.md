# Third-Party Notices

This project includes algorithms and optional runtime coefficient schemas derived from the following third-party open-source software:

---

## NatuPy

- **Upstream Repository**: `mino-minomushi/NatuPy`
- **Usage in `reverie-core`**:
  - `src/reverie/server/natupy_lite.js`: Pure JavaScript, Zero-GC port of the `SwayModel` reduced-order breast surface displacement dynamics, readout, and history-correction algorithm (`src/natupy/model.py` and `docs/MODEL.md`).
  - `runtime/natupy_coeffs/*.json` (optional local runtime assets, not tracked in Git): Precomputed NatuPy physical coefficient JSON files distributed under the same MIT License.
- **License**: MIT License

```text
MIT License

Copyright (c) 2026 るー (@ru__ru__ru__ru)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
