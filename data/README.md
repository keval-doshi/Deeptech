# Startup Map data

| File | What it is | Source | Licence |
|---|---|---|---|
| `../static/data/india-states.json` | Simplified shapes of the 36 states and union territories, for the 3D map | [DataMeet Community Maps](https://github.com/datameet/maps), India `States/Admin2` (follows the Survey of India boundary, including Jammu and Kashmir and Ladakh in full) | CC BY 4.0 |
| `india_cities.tsv` | 3,788 Indian cities and towns with coordinates, population, state and a few alternate spellings | [GeoNames](https://www.geonames.org/) `cities15000` and `admin1CodesASCII` | CC BY 4.0 |
| `india_state_points.tsv` | A point inside each state, used when only the state is known | Derived from the DataMeet shapes | CC BY 4.0 |

The credits page (`/credits`) and the map page carry the attribution these licences require.
The map's 3D library is three.js 0.187.0 (MIT), vendored in `static/vendor/three-0.187.0/` with its licence.

## Rebuilding

The files are committed, so the app needs no build step. To rebuild them (for example, after a boundary change):

1. Download DataMeet `States/Admin2.*` and GeoNames `cities15000.zip` and `admin1CodesASCII.txt`.
2. Run the `mapshaper` and `python tools/build_map_data.py` commands listed at the top of `tools/build_map_data.py`.
3. Check the result: `pytest tests/test_map.py` (36 states, Lakshadweep and Ladakh present, known cities found).

`india_cities.tsv` columns: `id` (GeoNames id), `name`, `state`, `lat`, `lng`, `population`, `parent` (for a part
of a bigger city, such as a suburb listed on its own: the city's id, else 0), `alternates` (`|`-separated).

To rebuild the three.js subset after changing the imports at the top of `static/js/startup-map.js`, follow the
command in `tools/map_vendor_entry.js`.
