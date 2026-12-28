# Our own address files

The venue form finds an address with [Geolonia's library](https://github.com/geolonia/normalize-japanese-addresses),
which reads plain files: a list of cities, a file per city, a town's part of a larger one. This serves them from
Promoreel's own host, for the prefectures an install covers. An address elsewhere isn't found, and the owner taps
the map. Without this, `PROMOREEL_ADDRESS_DATA` is unset and Geolonia's public server answers.

## Build the files (about 5 minutes, 515 MB for 埼玉, 千葉, 東京 and 神奈川)

```sh
git clone https://github.com/geolonia/japanese-addresses-v2 && cd japanese-addresses-v2
git checkout 57507cb            # see below
git apply PROMOREEL/deploy/addresses/catalogue.patch
npm ci --ignore-scripts
echo '{"lgCodes": ["^11", "^12", "^13", "^14"]}' > settings.json   # prefecture codes (JIS)
ABR_WORKERS=2 npm run run:all
rsync -a --delete out/api PROMOREEL/deploy/addresses/
docker build -t addresses:dev PROMOREEL/deploy/addresses
```

- **57507cb** is the last version writing the format the library reads (3.2.0). Later ones write a new one. When the
  library supports it, move both together.
- **catalogue.patch**: the government's catalogue comes with some entries doubled and others missing, at random. The
  patch gathers it over several fetches until every entry is there.

Set `PROMOREEL_ADDRESS_DATA=/addresses/ja` and send `/addresses/` on Promoreel's host to this server's port 8080.
Build again once or twice a year.

Data: [Geolonia 住所データ](https://github.com/geolonia/japanese-addresses-v2) (CC BY 4.0), made from the Digital
Agency's アドレス・ベース・レジストリ.
