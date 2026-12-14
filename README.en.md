# topo-mcp (English summary)

**Topographic processing of point clouds in natural language.**

*This is a short summary. The full documentation is in Spanish: [README.md](README.md) and [docs/](docs/). Issues and pull requests are welcome in English or Spanish.*

`topo-mcp` is an [MCP (Model Context Protocol)](https://modelcontextprotocol.io) server that lets Claude, or any MCP client, clean, classify and measure LiDAR or photogrammetric point clouds, and turn them into digital terrain models (DTM) and contour lines. It runs on proven open source engines: **PDAL**, **GDAL**, rasterio and SciPy.

Instead of clicking through menus, you describe the task:

> "Remove the noise from `survey.laz`, classify the ground, check the gaps and build a 0.5 m DTM with 1 m contours in DXF."

Claude picks the tools, adjusts the parameters to the terrain, checks the results with images and metrics, and iterates until the product is acceptable. Every step is logged and reproducible.

## What it does

35 tools ([reference, in Spanish](docs/herramientas.md)):

- **Exploration:** metadata, CRS, density, ASPRS class counts, plan and side views.
- **Preparation:** assign or transform the CRS (including compound CRS with a geoid grid), noise removal, thinning, clipping, merging, format conversion (LAS, LAZ, COPC, CSV, PLY; reads E57 and others).
- **Classification:** ground with SMRF, CSF or PMF; vegetation by height above ground; buildings.
- **Surfaces:** DTM by TIN or IDW, DSM, canopy height model, intensity image; 3D breaklines enforced in the TIN.
- **DTM quality:** gap diagnosis by cause, large-void mask, per-cell confidence raster (distance to measured ground), despike and smoothing with a vertical change cap.
- **Accuracy:** `check_accuracy`, absolute vertical accuracy against GNSS checkpoints following ASPRS Positional Accuracy Standards, 2nd ed. (2023): NVA pass/fail, VVA as found, blunders listed, not removed.
- **Deliverables:** generalized 3D contours (GPKG, DXF, SHP; DXF with Civil 3D–style layers and labels, checked with ArcGIS Pro but not yet tested in Civil 3D), TIN surface in LandXML 1.2 with guaranteed vertical tolerance, profiles, alignment with stationing and cross sections, cut and fill volumes with uncertainty (u, U95), surface differences with LoD95, slope and aspect, spot heights, registration between epochs, QC of a LiDAR delivery against contract specs, and an HTML delivery report.
- **Traceability:** every operation is logged in `topo_out/jobs.jsonl` (parameters, PDAL pipeline, inputs, outputs, checksums).

## Principles

- **Originals are never modified.** Outputs go to `<input folder>/topo_out/` and are never overwritten.
- **The CRS is never guessed.** If it is missing or geographic, metric operations stop and ask. The vertical datum must be declared, not assumed.
- **Nothing is invented silently.** Large DTM voids are masked or declared; every cell carries its distance to real data.
- **Check before delivering.** Tools return images and metrics so that Claude and the user can validate each step.

## Quick start

Requirements: [Miniforge](https://github.com/conda-forge/miniforge) and Claude Code or Claude Desktop.

```bash
git clone https://github.com/MikeRR11/topo-mcp.git
cd topo-mcp
conda env create -f environment.yml      # PDAL, GDAL, etc., and installs topo-mcp
conda activate nubes
topo-mcp-setup check                     # checks dependencies and that the server starts
topo-mcp-setup code                      # registers it in Claude Code
topo-mcp-setup desktop --wait --relaunch # registers it in Claude Desktop
```

Then open a new chat and ask, for example: *"Inspect `sample_data/terreno.laz` and run the full workflow with a 1 m DTM and 2 m contours."* Tool messages and reports are in Spanish.

## Validation, honestly

- **Ground classification** is benchmarked against the national LiDAR of Spain (PNOA, CNIG classification) on calibration tiles and on independent tiles that were used only once. Kappa ranges from 0.67 to 0.87 depending on terrain; this measures **agreement with the provider's classification, not absolute accuracy**.
- **Absolute accuracy** was measured against published GNSS checkpoints in USGS 3DEP projects (Colorado, Wyoming, Hawaii, Iowa, Washington). The non-vegetated vertical accuracy (RMSEV) of our DTM is at the level of the official USGS DEM: 4.4 cm vs 4.9 cm in Colorado and 7.0 cm vs 7.2 cm in Hawaii, but 3.8 cm vs 3.3 cm in Washington, where our DTM shows a small positive bias. One Iowa project failed with v0.4.0 because of a tool error (fixed in v0.4.1). These results are **not certifiable**, because the error of the checkpoint survey itself is not published.
- **Known limitations** are listed in detail in the Spanish README ([Limitaciones conocidas](README.md#limitaciones-conocidas)): steep scarps lose ground points, dense drone clouds (> ~500 pts/m²) lose ground in the refinement step, canyons under dense canopy can be taken as ground without a warning, and very dense clouds need a lot of memory.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Changes that affect ground classification or the DTM must be measured with the validation harness ([`bench/`](bench/README.md)) against the official baseline. Report security issues privately ([SECURITY.md](SECURITY.md)). To cite this software, use [CITATION.cff](CITATION.cff).

## License

Copyright © 2026 Michael Rojas. topo-mcp is free software, released under the [GNU General Public License, version 3 or (at your option) any later version](LICENSE). Processing your data with topo-mcp places no license on that data or on the products you generate.
