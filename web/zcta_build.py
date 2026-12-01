"""Rebuild zcta.tsv.gz, the weather tool's ZIP-to-place table, from the Census
Bureau's ZCTA gazetteer (public domain).

    curl -LO https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/2025_Gaz_zcta_national.zip
    python web/zcta_build.py 2025_Gaz_zcta_national.zip

Each line is a ZIP Code Tabulation Area and its internal point, to 4 decimals
(the precision the NWS takes): `19104<TAB>39.9585<TAB>-75.1989`.  A ZCTA is the
Census's area for a ZIP, so a ZIP with no area of its own (a PO box, a single
building, a new one) isn't in it.  The 2025 file was 51516a42...c84dbe
(sha256 of the zip), 33,791 areas.
"""

import gzip
import io
import sys
import zipfile


def main(path, out="web/zcta.tsv.gz"):
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith(".txt"))
        text = io.TextIOWrapper(z.open(name), encoding="utf-8")
        head = [h.strip() for h in next(text).split("|")]
        i, la, lo = head.index("GEOID"), head.index("INTPTLAT"), head.index("INTPTLONG")
        rows = []
        for line in text:
            f = [c.strip() for c in line.split("|")]
            if len(f) > max(i, la, lo) and len(f[i]) == 5 and f[i].isdigit():
                rows.append(f"{f[i]}\t{float(f[la]):.4f}\t{float(f[lo]):.4f}\n")
    rows.sort()
    with gzip.GzipFile(out, "wb", mtime=0) as g:
        g.write("".join(rows).encode())
    print(f"{len(rows)} areas -> {out}")


if __name__ == "__main__":
    main(*sys.argv[1:])
