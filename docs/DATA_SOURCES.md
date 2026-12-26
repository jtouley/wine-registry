# Data sources

The code is public. No outside data is in this repository: each file of a source is asked for once, and stays in the private lake
and its dataset as it was sent. Vivino answers are stored there as they arrive.

1. **`catalog/<source>.yaml`** names the files of a source by their SHA-256, with its version and the citation its authors ask for,
   its licence and where that is stated (`stated_at`), how DuckDB reads each file (`read`), and the query that makes one table of
   them (`table`). `refresh` and `make validate-odcs` refuse a source without a stated licence.
2. **`wine-registry refresh <source>`** stores what is not stored yet. It looks in the dataset first, then asks the publisher, and
   sends each source to the dataset as soon as it is here, also when a later one fails. `--from <folder>` takes files you already
   have. No other command asks a publisher.
3. **The file** is `raw/outside/<its SHA-256>`, byte for byte. A line in `raw/outside_files/` says where it came from, when, and
   under which licence.
4. **Everything after that** is made from the stored files, whose checksums are checked first. Another way of reading them is a new
   build. `wine-registry fetch` brings them from the dataset to another computer.

A file too large to keep is stored as a cut: a smaller table made from it by the query in `cut`. Its line has the query, and the
checksum and size of the publisher's file, so that anyone who has that file can make the cut again. X-Wines' 21 million ratings are
one: what is stored is how many ratings of each value a wine has. To change how a cut is made (`cut`, `read`, `member` or the name
of the file in the catalog) needs the publisher's file again: keep it, and give its folder with `--from`.

A new pin is a new file beside the old one; until it is stored, the source is left out with a warning. Tables in
`raw/external_snapshots/` (`snapshot` in the catalog) were made before the files themselves were stored. One is read until those
are there, as long as the catalog names the files it was made from. How the columns of the wine sources map to one table is in
`config/corpora.yaml`.

A stored file that is damaged is named by its path. It is not sent, and nothing is made from it. Delete it and run `refresh` for its
source: that takes it from the dataset when it is there.

The datasets and the text model are public and are downloaded without a key. The Hugging Face key (`HF_TOKEN`, or a saved login)
opens the private dataset and goes there alone. Hugging Face limits what one address may download without a key, in five minutes
and in 30 days. When it refuses, wait a few minutes and try again; if it still refuses, use another connection. On a shared
address, such as a cloud machine or an office, what others downloaded counts too. Its client may print the advice to set
`HF_TOKEN` or to log in: for these downloads that changes nothing.

| Source | What we take | Licence as verified | Use |
|---|---|---|---|
| [Quality wines in Italy and France](https://doi.org/10.6084/m9.figshare.25393261.v2), version 2 | 5,489 rows of PDO rules: colours, grapes, yields, density | CC BY 4.0 (see below) | Checks and fills appellations. Private snapshot |
| [Wine Reviews](https://huggingface.co/datasets/spawn99/wine-reviews), Hugging Face copy | 169,760 reviews: text, price, points, up to vintage 2017 | CC BY-NC-SA 4.0, as stated on the copy and on [Kaggle](https://www.kaggle.com/datasets/zynicide/wine-reviews) | Similar wines, usual prices, and summaries of a wine shown to the owner. Private only |
| [X-Wines](https://github.com/rogerioxavier/X-Wines), full version | 89,686 still wines: grapes, region, alcohol, average of at least 5 ratings | CC0 1.0 (`LICENSE` in the repository) | Similar wines. Private snapshot |
| [Vivino through Firecrawl](https://alexandria.firecrawl.dev/providers/vivino-com) | Ratings, community taste, US prices, drinking windows | Vivino's terms; no open licence | Fills gaps. Private only |
| [Open Food Facts](https://world.openfoodfacts.org) | Colour, country, alcohol by barcode | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) | The barcode of a label, when one was read |
| [Overture Maps places](https://docs.overturemaps.org/guides/places/) | US shops with beer, wine and spirits: name, address, phone, website | CDLA Permissive 2.0, Apache 2.0 and CC0 1.0, by who gave the data (see below) | Shops near a place. Private only. Release 2026-12-16.0, 53,626 places |
| [potion-base-8M](https://huggingface.co/minishlab/potion-base-8M) | A text model, run locally | MIT | Vectors of tasting text |

## Attribution

- Candiago S., Tscholl S., Bassani L., Fraga H., Egarter Vigl L. (2024), *Quality wines in Italy and France: A dataset
  of protected designation of origin specifications*, Data in Brief 54, 110408,
  <https://doi.org/10.1016/j.dib.2024.110408>. Unchanged here.
- de Azambuja R.X., Morais A.J., Filipe V. (2023), *X-Wines: A Wine Dataset for Recommender Systems and Machine Learning*, Big
  Data Cogn. Comput. 7, 20, <https://doi.org/10.3390/bdcc7010020>. The authors ask for this citation, licence or not.
- Wine Reviews was collected by zackthoutt from Wine Enthusiast.
- Open Food Facts contributors.
- Overture Maps Foundation, overturemaps.org. Data from Meta, Microsoft, PinMeTo, Krick, RenderSEO, DAC, BrightQuery, Birdeye,
  Uberall and the OpenTravel Alliance (CDLA Permissive 2.0) and from AllThePlaces (CC0 1.0). Copyright 2024 Foursquare Labs, Inc. All
  rights reserved. Foursquare data was transformed to the Overture schema (Apache 2.0). Every
  answer about shops carries the short form in `config/shops.yaml`.

## What the licences do and do not settle

- **The PDO register.** Figshare's own interface gives no licence for the file. The DataCite record of its DOI says CC BY 4.0, for
  version 2 and for the dataset as a whole, and so does the paper that describes it. We rely on the DataCite record.
- **Wine Reviews.** The licence is the collector's. The reviews were written by Wine Enthusiast, which did not grant it. So the
  text stays in the private lake, and no review is quoted in code, tests or documentation.
- **X-Wines.** The authors gathered it from the open web in 2022 and waived their own rights; the sites' are not mentioned. Of the
  21 million ratings only how many of each value a wine has is kept, and no user number.

## Wine shops

Overture Maps publishes a release each month and [keeps it for 60 days](https://docs.overturemaps.org/release-calendar/) at most. Its
places are tens of millions of rows, so what is stored is a file with the few that sell wine, made once from a release by the query in
`config/shops.yaml` (`made_with`). The checksum in the catalog is that file's: once the release is gone, nobody can make it again.

- **Which places:** those in the US listed as `beer_wine_spirits_store` or `liquor_store`, and those whose name says wine shop. These
  names are of the `taxonomy` field, which Overture has had since the release of December 2025. The older `categories` field, with other
  names, is gone since 2026-09-23.0, so the query needs a release that has `taxonomy`.
- **How the file is made:** the lines below, in an empty folder. Its `sha256sum` then goes into the catalog, and
  `wine-registry refresh overture_shops --from .` stores it, on a lake of its own that has no dataset (`WINE_REGISTRY_LAKE`): on a lake
  that has one, the command also makes and sends tables, and that is the online server's work. From there `Lake.connect_remote` and
  `Lake.push(..., tables=False)` send the file and its line alone.

  ```python
  import duckdb
  from wine_registry import contracts, settings

  release, shops = "2026-12-16.0", settings.config("shops")
  duckdb.execute("INSTALL httpfs; LOAD httpfs")
  # The bucket is open to everyone. Without this, a key in the environment would be sent to it, and refused.
  duckdb.execute(
      "CREATE SECRET (TYPE s3, KEY_ID '', SECRET '', REGION 'us-west-2', SCOPE 's3://overturemaps-us-west-2')"
  )
  files = contracts.literal(shops["made_from"].format(release=release))
  duckdb.sql(shops["made_with"].format(files=files)).write_parquet(f"overture_shops-{release}.parquet")
  ```

- **What is left out:** e-mail addresses. Stored but left out of the table are shops marked as closed, Bitcoin machines, which are named
  after the shop they stand in, and places that only have a name like a wine shop's: a winery, a builder of cellars, a distributor.
- **No OpenStreetMap data** is in the places, as Overture says there, so its licence (ODbL) doesn't apply.
- **Nobody is asked where the person is.** A town or a ZIP code is looked up among the shops' own addresses, on this computer.

## Vivino

Vivino has no public API, refuses automated clients and forbids scraping, so nothing here requests vivino.com or poses as a
browser. What the lake has comes from Firecrawl's catalogue, under the terms the owner accepts there, is paid for once within a
monthly budget (`config/vivino.yaml`), and stays private. Before each paid call the budget is read again from the lake, and
two programs never pay at the same time. A call that may have been charged counts, and a question that came to nothing is not
asked again for some days.

`wine-registry vivino-fill --max-credits N` looks up the cellar's own wines first, then loads the listings in the plan. It needs
`FIRECRAWL_API_KEY`. The client was written from Firecrawl's documentation and has not yet run against the live service.

## Pages the assistant reads

When a fact is missing, the assistant the person talks to may search the web with its own tools. This code sends no request of
its own there. The lake keeps the facts, the address, the publisher, the day and at most a very short quote, never a copied
review, and any address with "vivino" in it is refused. What is found stays in the private lake.

## Limits worth knowing

- Reviews end in 2017, and their prices with them. We found no dataset with a stated licence that has tasting text
  for named wines of later vintages.
- X-Wines has labels for body and acidity, which are not used: 91 % of the wines carry the value most common for their type, grape
  and region, and Chablis, Schiava and Grignolino are all "Full-bodied".
- Sparkling, sweet and fortified wines of X-Wines are left out, because the reference table cannot tell them from still ones.
- The years X-Wines gives a wine are those its users rated, right or not. A year the search does not know is no sign that the
  wine was not made.
- X-Wines names some regions by village and others by a wide area, so a region is a hint, not an appellation.
- The matching of cellar wines with Vivino was measured on X-Wines, not on Vivino's own answers.

## Looked at and left out

| Dataset | Licence stated | Why not |
|---|---|---|
| [WineSensed](https://doi.org/10.11583/DTU.23376560.v1) | CC BY-NC 4.0; its Hugging Face copy says CC BY-NC-ND 4.0 | Of 421,672 vintages only 108 come with a name, region, grape and price. The rest is text without a wine |
| [Zenodo 19473017](https://zenodo.org/records/19473017), Vivino reds | CC BY-NC 4.0 | 4,760 red wines without taste or text, scraped from vivino.com against its terms |
| Kaggle budnyak/wine-rating-and-price | CC BY-NC-ND 4.0 | Scraped from Vivino; no grape per wine, no currency |
| Kaggle joshuakalobbowles, top 10 countries | CC BY 4.0 | Mislabelled: the grape is assigned by country, so Chablis is Pinot Noir |
| Kaggle joshuakalobbowles/vivino-wine-data, fredericqiu, frotfl1pp; Hugging Face multabench (Vivino, Spain); Zenodo 24837264 | None, "unknown" or "other" | No stated licence |
| Hugging Face cipher982/wine-text-126k | CC BY 4.0 by the compiler | Shop texts whose own card says the shops keep their rights; no producer or grape |
| Kaggle manyregression, everyinfra | CC0 | Wine Enthusiast's reviews again, under a waiver the collector could not give |
| Hugging Face weaviate/xWinesWeb | | 1,000 wines of X-Wines |
| Zenodo 24458093 (GRAPE) | CC BY 4.0, restricted | No file to download |
| Zenodo 7339749, 7930185; Mendeley dtbm7n6npz | Not checked | Too small, rankings only, or ratings without wine names |
| Kaggle nikitatkachenko, ricardoh15, zhenyulin | CDLA-Permissive, ODbL, CC BY-NC-SA | Not examined: Kaggle limited anonymous downloads |
