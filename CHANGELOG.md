# Changelog

## [0.30.0](https://github.com/lakana-labs/lakana/compare/v0.29.0...v0.30.0) (2027-01-02)


### Features

* **core:** keep loads and table health right when a table's files are joined ([#1241](https://github.com/lakana-labs/lakana/issues/1241)) ([e399893](https://github.com/lakana-labs/lakana/commit/e399893c437f27345403a8e54a1c5fbc3abae1bd))
* **core:** write every field inside a nested column, whatever its name ([#1243](https://github.com/lakana-labs/lakana/issues/1243)) ([464ec55](https://github.com/lakana-labs/lakana/commit/464ec55324ef8e8eee297d5b2df669afc692b469))
* merge the small files of a table with lakana table compact ([#1244](https://github.com/lakana-labs/lakana/issues/1244)) ([6de3dd3](https://github.com/lakana-labs/lakana/commit/6de3dd34ca6af2f93c9954b5d3ab451b7f61df6a))


### Bug Fixes

* **cli:** leave no broken pipe message when an AI agent goes, and make tests faster ([#1238](https://github.com/lakana-labs/lakana/issues/1238)) ([5e18838](https://github.com/lakana-labs/lakana/commit/5e18838a7cd4eaf3bda21c6d0c4e27783f27dd58))
* **core:** keep a NULL list or map apart from an empty one ([#1242](https://github.com/lakana-labs/lakana/issues/1242)) ([4d0a533](https://github.com/lakana-labs/lakana/commit/4d0a5338ea01690d658c0654b708494c264c72df))

## [0.29.0](https://github.com/lakana-labs/lakana/compare/v0.28.0...v0.29.0) (2027-01-01)


### ⚠ BREAKING CHANGES

* `LAKANA_QUERY_LIMITS__MEMORY_LIMIT` is now `auto`: a query may use half of its worker's memory limit, and 1GB if the worker has none. To keep the old size, set it to `1GB`. A size you have set stays. Stored results of queries run by hand are deleted after 30 days; set `LAKANA_QUERY_RESULTS__KEEP_DAYS` before the upgrade to keep them longer. See the upgrade notes.

### Features

* **cli:** lakana bundle upgrade, with a backup first and verified images ([#1223](https://github.com/lakana-labs/lakana/issues/1223)) ([13e4969](https://github.com/lakana-labs/lakana/commit/13e496942d0c9dd98974dc0c0b72ce362344ece3))
* measured default limits, and query results are deleted after 30 days ([#1230](https://github.com/lakana-labs/lakana/issues/1230)) ([f6c0466](https://github.com/lakana-labs/lakana/commit/f6c046681b168bfee50563df939a354abdbbabd6))
* records of what each repository and table uses ([#1221](https://github.com/lakana-labs/lakana/issues/1221)) ([7f4ae3e](https://github.com/lakana-labs/lakana/commit/7f4ae3e8cad3f286ab57ce1a5069bfffd3942b53))
* run workers on several hosts, with a checked connection to PostgreSQL ([#1218](https://github.com/lakana-labs/lakana/issues/1218)) ([52c0927](https://github.com/lakana-labs/lakana/commit/52c0927e67235fe4853957bb3409a11fddef93f0)), refs [#35](https://github.com/lakana-labs/lakana/issues/35)
* **server:** a metrics endpoint for monitoring systems ([#1220](https://github.com/lakana-labs/lakana/issues/1220)) ([90e4c2a](https://github.com/lakana-labs/lakana/commit/90e4c2a299e4d330c68b2bcfcb97b32eaa35203e)), refs [#47](https://github.com/lakana-labs/lakana/issues/47)
* the server can tell administrators about a newer release ([#1222](https://github.com/lakana-labs/lakana/issues/1222)) ([f999f2d](https://github.com/lakana-labs/lakana/commit/f999f2d26af1d07a0607b28ba55d2f9cbc85d17a))
* **worker:** try a read that runs out of memory a second time ([#1233](https://github.com/lakana-labs/lakana/issues/1233)) ([20a77d8](https://github.com/lakana-labs/lakana/commit/20a77d881e314e3581874b0f403b47fedd9e9883))


### Bug Fixes

* **core:** read nested fields as the live files have them, keep a running task's snapshots ([#1235](https://github.com/lakana-labs/lakana/issues/1235)) ([bc4c344](https://github.com/lakana-labs/lakana/commit/bc4c344c2e7860bc57781ba7eb833c6908c95494))


### Performance Improvements

* **worker:** keep one query process started and waiting ([#1232](https://github.com/lakana-labs/lakana/issues/1232)) ([cf6f04a](https://github.com/lakana-labs/lakana/commit/cf6f04a39a9ad798044f322a7896994c0c5cfc3b))
* **worker:** tell DuckDB how many rows a table has ([#1234](https://github.com/lakana-labs/lakana/issues/1234)) ([5dc93d5](https://github.com/lakana-labs/lakana/commit/5dc93d5c9f339a08c9a644b1573c78fb3381e425))


### Documentation

* sizes for large tables, and where data and costs stay ([#1236](https://github.com/lakana-labs/lakana/issues/1236)) ([dc87a1f](https://github.com/lakana-labs/lakana/commit/dc87a1f7c27c9b2e5088f298f74d4ee890c65bb1))

## [0.28.0](https://github.com/lakana-labs/lakana/compare/v0.27.0...v0.28.0) (2026-12-30)


### Features

* queries larger than their memory use the disk ([#1210](https://github.com/lakana-labs/lakana/issues/1210)) ([879e4aa](https://github.com/lakana-labs/lakana/commit/879e4aa8dce743e26caf1ed06c9e2f66f849ccad)), refs [#82](https://github.com/lakana-labs/lakana/issues/82) [#276](https://github.com/lakana-labs/lakana/issues/276) [#84](https://github.com/lakana-labs/lakana/issues/84)
* **server:** several servers side by side, and fair shares of the upload slots ([#1211](https://github.com/lakana-labs/lakana/issues/1211)) ([346064a](https://github.com/lakana-labs/lakana/commit/346064ab95823d4b1f03043fb73277e5faeec8ed)), refs [#392](https://github.com/lakana-labs/lakana/issues/392) [#12](https://github.com/lakana-labs/lakana/issues/12)


### Bug Fixes

* **server:** let requests take turns, and close object store clients at once ([#1215](https://github.com/lakana-labs/lakana/issues/1215)) ([0c2073f](https://github.com/lakana-labs/lakana/commit/0c2073fbf9721fb87fce7b65a4491a14a4a364cd))


### Performance Improvements

* commits, maintenance and the catalog do less work ([#1209](https://github.com/lakana-labs/lakana/issues/1209)) ([bc7d303](https://github.com/lakana-labs/lakana/commit/bc7d303a01652f2e15acfa496c32897f8d706d9c)), refs [#943](https://github.com/lakana-labs/lakana/issues/943) [#69](https://github.com/lakana-labs/lakana/issues/69)
* return a query's first row sooner ([#1207](https://github.com/lakana-labs/lakana/issues/1207)) ([bfeee1c](https://github.com/lakana-labs/lakana/commit/bfeee1c051ca6ce3df14a469f88baad4c1e583fa)), refs [#294](https://github.com/lakana-labs/lakana/issues/294)


### Documentation

* the upgrade notes for 0.28.0 ([#1216](https://github.com/lakana-labs/lakana/issues/1216)) ([c3f7825](https://github.com/lakana-labs/lakana/commit/c3f782575b9429c0479ad533ffb228f61432b9f2))

## [0.27.0](https://github.com/lakana-labs/lakana/compare/v0.26.1...v0.27.0) (2026-12-28)


### Features

* **cli:** let AI agents query tables and follow runs over MCP ([#1197](https://github.com/lakana-labs/lakana/issues/1197)) ([c304d8d](https://github.com/lakana-labs/lakana/commit/c304d8dc3e796b933bc4761a115c016ce77b0281))
* **cli:** let AI agents read the catalog with lakana mcp serve ([#1194](https://github.com/lakana-labs/lakana/issues/1194)) ([1076155](https://github.com/lakana-labs/lakana/commit/1076155c4d84113b3313f57ee32a83f17f72d91f))
* **cli:** let AI agents start runs and deploy, behind explicit options ([#1200](https://github.com/lakana-labs/lakana/issues/1200)) ([9a5ff57](https://github.com/lakana-labs/lakana/commit/9a5ff573089e4785e70686f41822dbef84b689be))
* **cli:** share one MCP server over HTTP with lakana mcp serve --http ([#1201](https://github.com/lakana-labs/lakana/issues/1201)) ([ef9e70d](https://github.com/lakana-labs/lakana/commit/ef9e70ddce3196bfb8ef8b645405925bc5010c2f))


### Documentation

* the upgrade notes for 0.27.0 ([#1203](https://github.com/lakana-labs/lakana/issues/1203)) ([3abb6e2](https://github.com/lakana-labs/lakana/commit/3abb6e2a4960114e1e45b1ea9e975df366cdeb30))

## [0.26.1](https://github.com/lakana-labs/lakana/compare/v0.26.0...v0.26.1) (2026-12-27)


### Documentation

* name the upgrade notes of 0.26.1 ([#1192](https://github.com/lakana-labs/lakana/issues/1192)) ([b14eac6](https://github.com/lakana-labs/lakana/commit/b14eac61542f33b3e3db162fcbb6a5e317ee2032))


### Dependencies

* bump pyarrow to 27.0.0 and hypothesis to 6.177.3 ([#1190](https://github.com/lakana-labs/lakana/issues/1190)) ([ad54c79](https://github.com/lakana-labs/lakana/commit/ad54c79e362e6a9318a69c94036a5455f3e6c89e))

## [0.26.0](https://github.com/lakana-labs/lakana/compare/v0.25.0...v0.26.0) (2026-12-26)


### ⚠ BREAKING CHANGES

* The `json` message of a job has new field names and sends `null` for a field without a value, and a `VALUES` list takes only `ORDER BY`, `LIMIT` and `OFFSET`. See the upgrade notes.
* Some changes to policies, tables, retentions, administrators and repositories need the `ADMIN` role, creating a mask can answer 409, and a task token needs an environment that exists. See the upgrade notes.
* Renamed settings are refused under their old names, the web interface is on by default, deprecated keys of `lakana.yaml` and old name forms are refused, and the upgrade stops while the database holds one of them. Replace `compose.yaml` before you change `.env`, and run `lakana-server check-upgrade` first. See the upgrade notes.
* **cli:** With `--output json`, lists print an object with `items` and `next_cursor` instead of an array, and exit codes have one meaning each. The SDK and the command line refuse a server address with a query or a fragment. See the upgrade notes for every changed field, name and code.
* **sdk:** The SDK's `list()` methods return one page, `iter()` yields every item, and the `list_all`, `list_page` and `iter_all` variants are gone. The environment is the first argument, and optional arguments go by keyword. See the upgrade notes for the old and new calls.
* **server:** Several values and fields of the REST API have one spelling now: principal types, lineage directions, job states, the run trigger `on_demand`, `is_key`, and snapshot ids as text. A job's schedule is only in `triggers`. See "One spelling for every value" in the upgrade notes for the old and new values.
* **server:** Every list of the REST API answers `{items, next_cursor}`, 100 entries by default and at most 1,000. Follow `next_cursor` until it is null; the header `X-Next-Cursor` and the search's `offset` are gone. A 0.25 SDK or command line is refused: upgrade both together with the server. See "Every list has one shape and one paging" in the upgrade notes.
* **server:** Error answers of the REST API no longer have `type`; compare `code`. `detail` is always text, and field errors are in `problems`. Limits of one person answer 429 instead of 503 or 409, and two DELETE routes answer 204. The SDK raises new exception classes for 400, 408, 410, 429 and a busy server, and `error_type` is removed. The command line exits 13 for a failed run and 14 for a timeout. See "One error body, final statuses and exit codes" in the upgrade notes.

### Features

* **cli:** one JSON shape, one set of names and one meaning for every exit code ([#1171](https://github.com/lakana-labs/lakana/issues/1171)) ([9eaa0cd](https://github.com/lakana-labs/lakana/commit/9eaa0cde404c4ee03df79f6186d0e5d794f86f81))
* final stored names, the versions behind every result, and changes only an administrator makes ([#1173](https://github.com/lakana-labs/lakana/issues/1173)) ([b6eb771](https://github.com/lakana-labs/lakana/commit/b6eb771fdd260113180eb20f173ba79ead1e8064))
* one name for every setting, and an upgrade that stops while old forms are left ([#1172](https://github.com/lakana-labs/lakana/issues/1172)) ([fc2bacf](https://github.com/lakana-labs/lakana/commit/fc2bacf7af8812ae853f85c924838f39c0859573))
* **sdk:** one way to page, the environment first, and public names for every type ([#1170](https://github.com/lakana-labs/lakana/issues/1170)) ([e5f4bdf](https://github.com/lakana-labs/lakana/commit/e5f4bdf6d4fef17a2291f780b4411168f8b2d6cd))
* **server:** every list answers items and next_cursor, and pages the same way ([#1168](https://github.com/lakana-labs/lakana/issues/1168)) ([c6b1124](https://github.com/lakana-labs/lakana/commit/c6b1124e65530ed2024aa2f76dd4418ece4b6a9c))
* **server:** one error body with a stable code, and an SDK exception per kind of answer ([#1166](https://github.com/lakana-labs/lakana/issues/1166)) ([80ded54](https://github.com/lakana-labs/lakana/commit/80ded54fa0fffcaa2059c535d71b346cfbbcb90b))
* **server:** one spelling for every value of the REST API, and declared value sets ([#1169](https://github.com/lakana-labs/lakana/issues/1169)) ([edefceb](https://github.com/lakana-labs/lakana/commit/edefceb9dd5f889056a0b8bdd8a759b89c890378))
* the full stability promise, and a clearer json message for jobs ([#1182](https://github.com/lakana-labs/lakana/issues/1182)) ([89be01b](https://github.com/lakana-labs/lakana/commit/89be01b83b7a9a6fa91b2383cf9b5e45588e2c25))


### Documentation

* name the upgrade notes of 0.26.0 and mark M12 as built ([#1186](https://github.com/lakana-labs/lakana/issues/1186)) ([5407d8d](https://github.com/lakana-labs/lakana/commit/5407d8d024883789a5ee43f51915bcd467119c38))


### Dependencies

* update the base images, i18next and the interface's tools ([#1184](https://github.com/lakana-labs/lakana/issues/1184)) ([640bcd8](https://github.com/lakana-labs/lakana/commit/640bcd876267ebca7895d5ed4e664841ed83d28e))

## [0.25.0](https://github.com/lakana-labs/lakana/compare/v0.24.0...v0.25.0) (2026-12-24)


### ⚠ BREAKING CHANGES

* **catalog:** A new table, view, artifact or asset name may no longer end in two underscores and a word (`x__params`); Lakana keeps these for its own tables. Existing ones still work; a table or view can be renamed with `lakana table rename`, and an artifact stored under a new name and the old one dropped with `lakana artifact drop`. They are refused from 1.0.0.

### Features

* **catalog:** declare A/B tests of a model in lakana.yaml and record them ([#1047](https://github.com/lakana-labs/lakana/issues/1047)) ([62aec30](https://github.com/lakana-labs/lakana/commit/62aec30035cc966d52b7475c7d4d7f330e10e421))
* **catalog:** profile opted-in tables after each write and signal drift ([#1048](https://github.com/lakana-labs/lakana/issues/1048)) ([6ac93e3](https://github.com/lakana-labs/lakana/commit/6ac93e3899d0b3b35432935c55e3e12a10faa45e))
* **catalog:** reserve table names that end in two underscores and a word ([#1014](https://github.com/lakana-labs/lakana/issues/1014)) ([24bfb64](https://github.com/lakana-labs/lakana/commit/24bfb64cdd84ebee35be0476e1e25f23881ea06c))
* **cli:** compare a model's versions with lakana model compare ([#1155](https://github.com/lakana-labs/lakana/issues/1155)) ([5d28793](https://github.com/lakana-labs/lakana/commit/5d28793e945752e88a1d0328f3dcfee8bdc4614b))
* compare a model's versions and find its comparison tables ([#1154](https://github.com/lakana-labs/lakana/issues/1154)) ([3742027](https://github.com/lakana-labs/lakana/commit/37420275db0689001342338677258ad1b157f7ef))
* **core:** a model's params and metrics as tables ([#989](https://github.com/lakana-labs/lakana/issues/989)) ([239fffb](https://github.com/lakana-labs/lakana/commit/239fffb323223cb049a13c9e001bd474f9c1d6de))
* **core:** column profiles and drift measures ([#1026](https://github.com/lakana-labs/lakana/issues/1026)) ([bd26dd5](https://github.com/lakana-labs/lakana/commit/bd26dd5ba9c9f89193241ca145d3227f08488363))
* **core:** deprecation notices on every surface ([#1004](https://github.com/lakana-labs/lakana/issues/1004)) ([60b9d2b](https://github.com/lakana-labs/lakana/commit/60b9d2b88c6322713b3a6b872aa4f80a1c4513a2))
* **core:** model versions in the artifact store, with their training record ([#957](https://github.com/lakana-labs/lakana/issues/957)) ([e42abd9](https://github.com/lakana-labs/lakana/commit/e42abd9a4ac3d56bc2efdc448b2cce0052892d53))
* **core:** named model versions per environment, set by a deploy ([#997](https://github.com/lakana-labs/lakana/issues/997)) ([79864c9](https://github.com/lakana-labs/lakana/commit/79864c9e57b46e3726252691fc0804c002e7af63))
* **core:** write a table in parts and commit once ([#941](https://github.com/lakana-labs/lakana/issues/941)) ([83c0fd4](https://github.com/lakana-labs/lakana/commit/83c0fd4a3433cd9c8dabe13ea5f819f5645ca61a))
* **query:** read a task's query result in parts ([#940](https://github.com/lakana-labs/lakana/issues/940)) ([1d0b34a](https://github.com/lakana-labs/lakana/commit/1d0b34a05975e1194eac876493a6d456945b689d))
* reserve names and values for features after v1.0.0 ([#1006](https://github.com/lakana-labs/lakana/issues/1006)) ([765e238](https://github.com/lakana-labs/lakana/commit/765e2381fc1851dec472fe2e6b6ad4764da3d68b)), refs [#974](https://github.com/lakana-labs/lakana/issues/974)
* **sdk:** accept values a newer server adds to open lists ([#996](https://github.com/lakana-labs/lakana/issues/996)) ([91985f8](https://github.com/lakana-labs/lakana/commit/91985f89a9028dd07b921b7b26c318d58c21d3d5)), refs [#964](https://github.com/lakana-labs/lakana/issues/964)
* **sdk:** an asset can read its own run with ctx.run ([#1158](https://github.com/lakana-labs/lakana/issues/1158)) ([b3461a9](https://github.com/lakana-labs/lakana/commit/b3461a9f08ab42be4fc7aec128e0222450798b7c))
* **sdk:** batched inputs and yielded outputs for Python assets ([#944](https://github.com/lakana-labs/lakana/issues/944)) ([9bcb90d](https://github.com/lakana-labs/lakana/commit/9bcb90dbe00facb6cd95c8dc947fb02369c66ea8))
* **sdk:** compare model versions with lakana.evaluate and lakana.compare ([#1025](https://github.com/lakana-labs/lakana/issues/1025)) ([f64ce99](https://github.com/lakana-labs/lakana/commit/f64ce993418d04f4db34ffb93755811e641814a9))
* **sdk:** lakana.compare_groups, and an A/B test end to end ([#1072](https://github.com/lakana-labs/lakana/issues/1072)) ([3a8a4e2](https://github.com/lakana-labs/lakana/commit/3a8a4e25a8a22275af110265a244cdae355d44c5))
* **sdk:** lakana.outcome_set joins outcomes to any time-stamped table ([#1062](https://github.com/lakana-labs/lakana/issues/1062)) ([580c10c](https://github.com/lakana-labs/lakana/commit/580c10c95b0592930d713be132da10eff6818714))
* **sdk:** load a model and score with its features ([f356921](https://github.com/lakana-labs/lakana/commit/f3569210ee1242e688e54613bb18b800a0069329))
* **sdk:** output="model", lakana.Model and logged metrics ([#960](https://github.com/lakana-labs/lakana/issues/960)) ([f17ce9a](https://github.com/lakana-labs/lakana/commit/f17ce9a751c4526359c4547fa2eae4edc2922540))
* **sdk:** score by pointer, with challengers in shadow ([#1013](https://github.com/lakana-labs/lakana/issues/1013)) ([93d86e7](https://github.com/lakana-labs/lakana/commit/93d86e72cf4dce5bcb771793aed742c516e75198))
* **sdk:** score with an A/B split, act by arm ([#1058](https://github.com/lakana-labs/lakana/issues/1058)) ([bc44601](https://github.com/lakana-labs/lakana/commit/bc446015edeed8735e1eb5c3f6832978fefe1699))
* **sdk:** store statsforecast and sktime models without pickle ([#1159](https://github.com/lakana-labs/lakana/issues/1159)) ([1d658f5](https://github.com/lakana-labs/lakana/commit/1d658f5307bbbfb3f6a2446dc619911d2c7f624e))
* **server:** model routes, SDK and CLI follow the house rules ([af19314](https://github.com/lakana-labs/lakana/commit/af19314d0583cd1159ebb1959c49a6972c914dbc))
* **server:** read a model's A/B tests, their history and group sizes ([#1061](https://github.com/lakana-labs/lakana/issues/1061)) ([924f81f](https://github.com/lakana-labs/lakana/commit/924f81f4c598f683142c43b79b0cc8fcf359bb7c))
* **server:** read a model's drift and its training profile ([#1059](https://github.com/lakana-labs/lakana/issues/1059)) ([d68bc59](https://github.com/lakana-labs/lakana/commit/d68bc5912725eb634665918b73a5cc0e6caf0b9c))
* **server:** read a model's pointers and their history ([#1003](https://github.com/lakana-labs/lakana/issues/1003)) ([3b7081e](https://github.com/lakana-labs/lakana/commit/3b7081e4371493b01ce8f40e07a5f942496fde71))
* **server:** read a table's profiles, and drift on the Health tab ([#1051](https://github.com/lakana-labs/lakana/issues/1051)) ([236928c](https://github.com/lakana-labs/lakana/commit/236928c03566f4ecbf2cbd3217e34388168f399d))
* **server:** refuse a newer client in words, and run older locks on a newer worker ([#1019](https://github.com/lakana-labs/lakana/issues/1019)) ([c10bd7f](https://github.com/lakana-labs/lakana/commit/c10bd7f211232e615c10a151c387ad873487b3d8))
* **server:** when a model was last trained and how it drifts, in the models list ([#1075](https://github.com/lakana-labs/lakana/issues/1075)) ([ef373b4](https://github.com/lakana-labs/lakana/commit/ef373b4ebb9a880f771f173850b465284920219a))
* **ui:** a column's full drift profile ([#1076](https://github.com/lakana-labs/lakana/issues/1076)) ([7f0cf34](https://github.com/lakana-labs/lakana/commit/7f0cf34a15ee6b06ef3a554ca4d1f4c91af55986))
* **ui:** a model version's page ([#1153](https://github.com/lakana-labs/lakana/issues/1153)) ([8d9e627](https://github.com/lakana-labs/lakana/commit/8d9e627de135bb3c29ef8ab1f9ed6dcfabab1eac))
* **ui:** the Models area, a model's page and its A/B tests ([#1078](https://github.com/lakana-labs/lakana/issues/1078)) ([f4ddb39](https://github.com/lakana-labs/lakana/commit/f4ddb399bc7cc057c71818a2c6e09684b3f34457))
* **worker:** a model's training profile, feature drift and prediction drift ([#1053](https://github.com/lakana-labs/lakana/issues/1053)) ([d8ad90d](https://github.com/lakana-labs/lakana/commit/d8ad90db6548e9aa24fc0e89b413184e13001381))
* **worker:** a task's read records the snapshots it read ([#946](https://github.com/lakana-labs/lakana/issues/946)) ([efb6835](https://github.com/lakana-labs/lakana/commit/efb68355dbc587b124b194345817ef9980276711))


### Bug Fixes

* bound the work of reading one SQL statement ([#1148](https://github.com/lakana-labs/lakana/issues/1148)) ([5dfff53](https://github.com/lakana-labs/lakana/commit/5dfff53f0a740fbf141d048cd1342ba95c225f69))
* **catalog:** keep a dropped tracking table's name from a deploy ([#1021](https://github.com/lakana-labs/lakana/issues/1021)) ([4e88689](https://github.com/lakana-labs/lakana/commit/4e88689e44de2ebd0f0ef83fa5a342de3cdde08c)), refs [#1016](https://github.com/lakana-labs/lakana/issues/1016)
* **catalog:** name the asset in the pointer and latest-version deploy warnings ([#1095](https://github.com/lakana-labs/lakana/issues/1095)) ([8ef4c0b](https://github.com/lakana-labs/lakana/commit/8ef4c0bde54b6779b16478d7d2fe15d734ee4cd7)), refs [#1089](https://github.com/lakana-labs/lakana/issues/1089)
* **catalog:** show a deploy refusal that names a model only to the model's readers ([#1087](https://github.com/lakana-labs/lakana/issues/1087)) ([5771fe2](https://github.com/lakana-labs/lakana/commit/5771fe2fbf5f04d8dc8e0ac6a49fa629fddb4616)), refs [#1049](https://github.com/lakana-labs/lakana/issues/1049)
* **cli:** count the pointers of models you may not read in lakana undeploy ([#1096](https://github.com/lakana-labs/lakana/issues/1096)) ([686c802](https://github.com/lakana-labs/lakana/commit/686c8028b0945b5e0de2df00f239b9d3a0014a32)), refs [#1000](https://github.com/lakana-labs/lakana/issues/1000)
* **cli:** lakana run and runs.wait wait for the drift their run queued ([#1071](https://github.com/lakana-labs/lakana/issues/1071)) ([5c4da6d](https://github.com/lakana-labs/lakana/commit/5c4da6d391e38776516acf4f2081f553255ad421)), refs [#1069](https://github.com/lakana-labs/lakana/issues/1069)
* **cli:** name the A/B tests an undeploy ends ([#1113](https://github.com/lakana-labs/lakana/issues/1113)) ([5fbf242](https://github.com/lakana-labs/lakana/commit/5fbf242a1368d9b7d6433fc874b4eff02ffb1d51)), refs [#1098](https://github.com/lakana-labs/lakana/issues/1098)
* **core:** hide a project version's training sets from a reader who may not read their tables ([f356921](https://github.com/lakana-labs/lakana/commit/f3569210ee1242e688e54613bb18b800a0069329))
* **core:** name the asset in the ab_test_not_joined deploy warning ([#1088](https://github.com/lakana-labs/lakana/issues/1088)) ([d749d4a](https://github.com/lakana-labs/lakana/commit/d749d4a87b384197b33e05a025c665c53ff638a8)), refs [#1073](https://github.com/lakana-labs/lakana/issues/1073)
* **core:** pick a model's drift summary in one order, whatever the rows' order ([#1107](https://github.com/lakana-labs/lakana/issues/1107)) ([7843697](https://github.com/lakana-labs/lakana/commit/78436971805b4b94f8cbb2fb843174ec5f87afe6))
* **core:** refuse a model commit whose tables its run may not write, before the version ([#1083](https://github.com/lakana-labs/lakana/issues/1083)) ([acdd849](https://github.com/lakana-labs/lakana/commit/acdd8497eb945f7ca6007a0c34c874c359ef596d)), refs [#991](https://github.com/lakana-labs/lakana/issues/991)
* **core:** word the own-predictions refusal for an asset that reads another repository's model ([#1097](https://github.com/lakana-labs/lakana/issues/1097)) ([e68acbf](https://github.com/lakana-labs/lakana/commit/e68acbffa8056b7de4d61cce083623abea48dbd8)), refs [#988](https://github.com/lakana-labs/lakana/issues/988)
* cut nested lists of a query result page without copying their labels ([#1163](https://github.com/lakana-labs/lakana/issues/1163)) ([b1fe252](https://github.com/lakana-labs/lakana/commit/b1fe2522751b3d8f37e1c1ab8e722d759b680bb5))
* limits for query results, merges and files that are read ([#1162](https://github.com/lakana-labs/lakana/issues/1162)) ([5d81831](https://github.com/lakana-labs/lakana/commit/5d81831c4d179f226639b60606a9454a8c172dcb))
* say what an empty deploy and missing drift results mean ([#1160](https://github.com/lakana-labs/lakana/issues/1160)) ([099bb88](https://github.com/lakana-labs/lakana/commit/099bb888d099bd0b92454feb1cbc9d7e053755e8))
* **sdk:** count a split run's distinct entities on disk past a million keys ([#1092](https://github.com/lakana-labs/lakana/issues/1092)) ([61d3d37](https://github.com/lakana-labs/lakana/commit/61d3d373f8540954045840cc3ccfda08d4664004)), refs [#1060](https://github.com/lakana-labs/lakana/issues/1060)
* **sdk:** give a refused read the hint for its real reason, and a refused download its hint ([#1099](https://github.com/lakana-labs/lakana/issues/1099)) ([5978e0d](https://github.com/lakana-labs/lakana/commit/5978e0d96cb68fcbb057682ea6531201054416a9)), refs [#956](https://github.com/lakana-labs/lakana/issues/956)
* **sdk:** read each pointer's scoring set just before its call ([#1090](https://github.com/lakana-labs/lakana/issues/1090)) ([a8ab8c0](https://github.com/lakana-labs/lakana/commit/a8ab8c093c766fe8d3cdc4d34328782435b756dc)), refs [#1022](https://github.com/lakana-labs/lakana/issues/1022)
* **sdk:** refuse a bad batch with its remedy, and withdraw the upload of a stopped run ([#1114](https://github.com/lakana-labs/lakana/issues/1114)) ([2fe8d79](https://github.com/lakana-labs/lakana/commit/2fe8d793039a27b3bd83f38f363e8ed0a758bc1d)), refs [#945](https://github.com/lakana-labs/lakana/issues/945)
* the open M8 follow-ups on models, uploads, tests and CI ([#1161](https://github.com/lakana-labs/lakana/issues/1161)) ([716f44d](https://github.com/lakana-labs/lakana/commit/716f44d74c77d21342fe622b2526f7924802d958)), refs [#958](https://github.com/lakana-labs/lakana/issues/958) [#961](https://github.com/lakana-labs/lakana/issues/961) [#992](https://github.com/lakana-labs/lakana/issues/992) [#1001](https://github.com/lakana-labs/lakana/issues/1001) [#1018](https://github.com/lakana-labs/lakana/issues/1018) [#1020](https://github.com/lakana-labs/lakana/issues/1020) [#1023](https://github.com/lakana-labs/lakana/issues/1023) [#1028](https://github.com/lakana-labs/lakana/issues/1028) [#1043](https://github.com/lakana-labs/lakana/issues/1043) [#1082](https://github.com/lakana-labs/lakana/issues/1082)
* **ui:** keep Cancel and its focus while a dialog reads what it acts on ([#1112](https://github.com/lakana-labs/lakana/issues/1112)) ([310d8fb](https://github.com/lakana-labs/lakana/commit/310d8fb4af177c481ba93e5e53b8ea39e0603446))
* **ui:** read a view's page once after a text language was saved ([#1110](https://github.com/lakana-labs/lakana/issues/1110)) ([cee3d3c](https://github.com/lakana-labs/lakana/commit/cee3d3c4918cc6cac1206eba6c42bd3e7c547913))
* **worker:** file every model drift result under its scoring asset ([#1085](https://github.com/lakana-labs/lakana/issues/1085)) ([d1b7783](https://github.com/lakana-labs/lakana/commit/d1b7783c8d2ecbf443ce640b53c02c01c67c6954)), refs [#1057](https://github.com/lakana-labs/lakana/issues/1057)
* **worker:** finish a drift marker whose failure cannot be recorded ([#1094](https://github.com/lakana-labs/lakana/issues/1094)) ([bc2c313](https://github.com/lakana-labs/lakana/commit/bc2c313455be4a010e779fe21e72e7230a33e1de)), refs [#1086](https://github.com/lakana-labs/lakana/issues/1086)
* **worker:** record a refused input read as permission_denied, not build_failed ([#954](https://github.com/lakana-labs/lakana/issues/954)) ([317ed17](https://github.com/lakana-labs/lakana/commit/317ed1782c176bd872401edcb355b670d2150354)), refs [#897](https://github.com/lakana-labs/lakana/issues/897)


### Performance Improvements

* **server:** read the routes' documented text when the OpenAPI document is first built ([#1120](https://github.com/lakana-labs/lakana/issues/1120)) ([b250bb5](https://github.com/lakana-labs/lakana/commit/b250bb50f17f21402ed281e31f956405fa894d0d))


### Documentation

* a stability promise for every public surface, and house rules ([#993](https://github.com/lakana-labs/lakana/issues/993)) ([1b76d9e](https://github.com/lakana-labs/lakana/commit/1b76d9e6623156f3b61f5cff1771866bd4900e51)), refs [#987](https://github.com/lakana-labs/lakana/issues/987)
* show the spend_model artifact at 640 B, as scikit-learn 1.10 writes it ([#1042](https://github.com/lakana-labs/lakana/issues/1042)) ([8f2dd01](https://github.com/lakana-labs/lakana/commit/8f2dd0119a20b981ddfbd6c19571c960011546c2))
* sort the upgrade notes of 0.24.0 and 0.25.0 by release ([#1165](https://github.com/lakana-labs/lakana/issues/1165)) ([7ef7a09](https://github.com/lakana-labs/lakana/commit/7ef7a09cf0f8908ee30f83d53a70fa613d4118a3))
* the machine learning tutorial in two parts, and M8 in the concept pages ([#1157](https://github.com/lakana-labs/lakana/issues/1157)) ([25bbbdd](https://github.com/lakana-labs/lakana/commit/25bbbdd7ad68e8741dfe60a406289349ca18b121))
* the new plan to v1.0.0, with a stable contract for every public surface ([#986](https://github.com/lakana-labs/lakana/issues/986)) ([08eeae2](https://github.com/lakana-labs/lakana/commit/08eeae2f3ed516b90a78046a9f97304626a67958))


### Dependencies

* bump i18next from 27.2.13 to 27.2.15 in /ui in the ui-runtime group across 1 directory ([#1132](https://github.com/lakana-labs/lakana/issues/1132)) ([ad74417](https://github.com/lakana-labs/lakana/commit/ad74417b27826bebec2991511b38ca2940007923))
* bump the Python packages, ruff, ty and uv ([#1138](https://github.com/lakana-labs/lakana/issues/1138)) ([4f5fa63](https://github.com/lakana-labs/lakana/commit/4f5fa63c5264d804e10c4f995c9dcb50a1b96faa))
* bump webauthn, uvicorn, typer and the development tools ([#1151](https://github.com/lakana-labs/lakana/issues/1151)) ([283390a](https://github.com/lakana-labs/lakana/commit/283390a0a27f6680672f69b52fa72f4a19772481))
* update the GitHub Actions, the base images and uv in the images ([#1134](https://github.com/lakana-labs/lakana/issues/1134)) ([dc22184](https://github.com/lakana-labs/lakana/commit/dc2218444fcbee2dba9e240f88565393da6dad0b))
* update the interface packages and development tools ([#1131](https://github.com/lakana-labs/lakana/issues/1131)) ([4a15e2f](https://github.com/lakana-labs/lakana/commit/4a15e2f78c43fd84fb48d0d447f079dc135d91de))

## [0.24.0](https://github.com/lakana-labs/lakana/compare/v0.23.1...v0.24.0) (2026-12-05)


### ⚠ BREAKING CHANGES

* **security:** New personal and service-account tokens expire after 90 days unless the request asks for fewer days, or for more up to the instance's maximum (90 days by default). An administrator may raise the maximum, up to 365 days and separately for people and service accounts, and may allow tokens that never expire, only in the web interface (Settings → Sign-in, API tokens) after a passkey touch; a token, the command line's included, may only narrow these rules (`lakana sign-in settings --token-max-days DAYS --service-account-token-max-days DAYS --no-tokens-without-expiry`) and gets 403 for a widening. A token that never expires (`lakana token issue NAME LABEL --expires-in never`, `no_expiry`) is refused unless an administrator allowed it. Tokens issued before this release keep working without expiry; the token lists mark them `exceeds_policy`. Replace them with `lakana token issue` and revoke the old ones. Scripts and CI secrets must now be renewed before their token expires.

### Features

* a glossary in the Catalog, and the language of catalog texts in the user menu ([#832](https://github.com/lakana-labs/lakana/issues/832)) ([#912](https://github.com/lakana-labs/lakana/issues/912)) ([1b11126](https://github.com/lakana-labs/lakana/commit/1b111264b9bf3dd07ff28af55324e3f675c1fe7c))
* **catalog:** let a SQL table asset change its columns with evolve_schema ([#889](https://github.com/lakana-labs/lakana/issues/889)) ([1915f97](https://github.com/lakana-labs/lakana/commit/1915f971c10f8eb917cf98f8f0f05a11407bb6bd)), closes [#405](https://github.com/lakana-labs/lakana/issues/405)
* **core:** kind: feature, with an entity key and a time ([#888](https://github.com/lakana-labs/lakana/issues/888)) ([79880b0](https://github.com/lakana-labs/lakana/commit/79880b0ec7f720e0cbcb9e50b686c11570159f73))
* **core:** let a history table take a new column, filled in place in its current versions ([#890](https://github.com/lakana-labs/lakana/issues/890)) ([06b63f7](https://github.com/lakana-labs/lakana/commit/06b63f719f198befab27d663aa287abfb11e6a39)), closes [#426](https://github.com/lakana-labs/lakana/issues/426)
* **policy:** compare a timestamptz column with a moment written with its offset ([#887](https://github.com/lakana-labs/lakana/issues/887)) ([15c5dbb](https://github.com/lakana-labs/lakana/commit/15c5dbb07799b5a55478960491bf85937c859ae9)), closes [#175](https://github.com/lakana-labs/lakana/issues/175)
* **policy:** show the reader's own SQL errors on a table with a row filter or column mask ([#882](https://github.com/lakana-labs/lakana/issues/882)) ([c3f8d52](https://github.com/lakana-labs/lakana/commit/c3f8d529b47d1cb3cdf4dc222060d906000d75a2)), closes [#176](https://github.com/lakana-labs/lakana/issues/176)
* search from Ctrl K and a results page, with counts per kind ([#832](https://github.com/lakana-labs/lakana/issues/832)) ([#914](https://github.com/lakana-labs/lakana/issues/914)) ([b0079f4](https://github.com/lakana-labs/lakana/commit/b0079f4ce953770a91c3f9ce02d6ce7a8c642cf7))
* **security:** expire new API tokens after 90 days, with an instance-wide maximum ([db6323c](https://github.com/lakana-labs/lakana/commit/db6323c631f6b4ce1a6e96e7b8fcb4cb9835125c))
* **security:** warn at deploy when a project file looks like it holds a credential ([#898](https://github.com/lakana-labs/lakana/issues/898)) ([9547b07](https://github.com/lakana-labs/lakana/commit/9547b07750996e92746cb642086cf2ec69932a6c)), closes [#561](https://github.com/lakana-labs/lakana/issues/561)
* **ui:** follow-ups from the [#832](https://github.com/lakana-labs/lakana/issues/832) look-and-use review ([#931](https://github.com/lakana-labs/lakana/issues/931)) ([8cb3783](https://github.com/lakana-labs/lakana/commit/8cb37838c48aa932f0c8f4d25e03bd4cc05c1456)), closes [#930](https://github.com/lakana-labs/lakana/issues/930)
* **ui:** impact, used by, join paths, check and signal history on the table page ([#832](https://github.com/lakana-labs/lakana/issues/832)) ([#903](https://github.com/lakana-labs/lakana/issues/903)) ([9df8315](https://github.com/lakana-labs/lakana/commit/9df8315cfac219548e28cbc27e59cff2ab53f658))
* **ui:** package indexes, project versions and worker caches in Settings and Jobs ([#832](https://github.com/lakana-labs/lakana/issues/832)) ([#910](https://github.com/lakana-labs/lakana/issues/910)) ([ef0fb02](https://github.com/lakana-labs/lakana/commit/ef0fb02e8f9ea7fc9573ec8c55b1b85efbade795))
* **ui:** send a test, a run's notifications and a task's history on the Jobs pages ([#832](https://github.com/lakana-labs/lakana/issues/832)) ([#907](https://github.com/lakana-labs/lakana/issues/907)) ([4372546](https://github.com/lakana-labs/lakana/commit/4372546f31e95c9ac5c564130277086b62593bd5))


### Bug Fixes

* clear the open code-scanning alerts and stop secret scanning on the vendored gitleaks rules ([#916](https://github.com/lakana-labs/lakana/issues/916)) ([08c8786](https://github.com/lakana-labs/lakana/commit/08c87866e4a1c9a9ebbc3b2edd21c02758dfbee5))
* keep opentelemetry-api below 1.46, which breaks FastAPI's request telemetry ([#933](https://github.com/lakana-labs/lakana/issues/933)) ([0d08f93](https://github.com/lakana-labs/lakana/commit/0d08f9392387c4dc9895ec4b388e37ae2482c770))
* **query:** rename names with a dot inside one part; refuse queries of their tables until then ([#900](https://github.com/lakana-labs/lakana/issues/900)) ([16c761a](https://github.com/lakana-labs/lakana/commit/16c761aac9ac3968ed1dcbfe79790deffde2c5a4)), closes [#563](https://github.com/lakana-labs/lakana/issues/563)
* refuse a VALUES list with a JOIN the way sqlglot 30.36 reads it ([#937](https://github.com/lakana-labs/lakana/issues/937)) ([c0ae3c4](https://github.com/lakana-labs/lakana/commit/c0ae3c48dd1784f4e499d93362cfc2b9d00b9b10))
* **security:** upgrade libzstd1 in the server and task images ([#917](https://github.com/lakana-labs/lakana/issues/917)) ([c5896df](https://github.com/lakana-labs/lakana/commit/c5896df3db651fb1ff50802bbff9806b59bd4544))
* **ui:** take cross-spawn 7.1.2 for GHSA-ghv9-86vm-4v8m ([#896](https://github.com/lakana-labs/lakana/issues/896)) ([3aad2c1](https://github.com/lakana-labs/lakana/commit/3aad2c16bb6a8357458d40b6e130689f3778e288))


### Documentation

* the API reference follow-ups: field texts, data classes, lists, one credential note ([#883](https://github.com/lakana-labs/lakana/issues/883)) ([1fb2cf8](https://github.com/lakana-labs/lakana/commit/1fb2cf8c1c374983e2ac31958cb726b4ae89f478)), closes [#654](https://github.com/lakana-labs/lakana/issues/654)
* the roadmap adds M11, ease of use, before M10 ([#885](https://github.com/lakana-labs/lakana/issues/885)) ([97d87b7](https://github.com/lakana-labs/lakana/commit/97d87b73791ee9a9aa1a446509c59f99b9749bda))
* the roadmap says M7 shipped in 0.23.1 and puts spatial data first after v1.0.0 ([#879](https://github.com/lakana-labs/lakana/issues/879)) ([b9717c0](https://github.com/lakana-labs/lakana/commit/b9717c0e0c7f01691d7c40685147467b095958ef))


### Dependencies

* bump the images group with 2 updates ([#919](https://github.com/lakana-labs/lakana/issues/919)) ([062d2f3](https://github.com/lakana-labs/lakana/commit/062d2f3cfdcc59331c09a39155fb1aa428981013))
* bump the python group across 1 directory with 10 updates ([#939](https://github.com/lakana-labs/lakana/issues/939)) ([950ba72](https://github.com/lakana-labs/lakana/commit/950ba72beaadfcac464854d028027613460cebb8))
* bump the ui-runtime group across 1 directory with 4 updates ([#920](https://github.com/lakana-labs/lakana/issues/920)) ([7e7d445](https://github.com/lakana-labs/lakana/commit/7e7d445a3fa1395c00ebc863cb1e65dbca4e6050))
* bump ty from 0.0.109 to 1.0.0 ([#928](https://github.com/lakana-labs/lakana/issues/928)) ([7e42bd9](https://github.com/lakana-labs/lakana/commit/7e42bd9b67290594731296687aa8b3b8a83a2eeb))

## [0.23.1](https://github.com/lakana-labs/lakana/compare/v0.23.0...v0.23.1) (2026-11-29)


### Bug Fixes

* **ui:** keep the focus off the page when Cancelling… goes; read around Firefox's reflection crash ([#870](https://github.com/lakana-labs/lakana/issues/870)) ([3452a1b](https://github.com/lakana-labs/lakana/commit/3452a1b9e85163257b01912310617afbb91b632d))


### Documentation

* 0.23.0 was never published; 0.23.1 carries its changes ([#877](https://github.com/lakana-labs/lakana/issues/877)) ([fd7868e](https://github.com/lakana-labs/lakana/commit/fd7868e4151f47e500ee8662c4e204c5f66e6295))

## [0.23.0](https://github.com/lakana-labs/lakana/compare/v0.22.0...v0.23.0) (2026-11-28)


### ⚠ BREAKING CHANGES

* **security:** A LAKANA_OIDC__CLIENT_ID or LAKANA_OIDC__CLIENT_SECRET without LAKANA_OIDC__ISSUER (unset or empty) now stops the server at start-up; earlier releases started with single sign-on off when these were set directly. Set the issuer, or remove the client id and secret (or leave all three empty) to keep single sign-on off. An empty LAKANA_OIDC__ or LAKANA_CI_OIDC__ setting now counts as not set.
* **security:** A new namespace, table or view name may hold only letters, decimal digits, '_', '-' and the plain space, and no letter, mark or digit Unicode confuses with '.', '/', a backslash or ':' (such as U+A4F8 or U+0660, which look like '.'); a symbol such as '$' or '(' is refused with 422, and a deploy refuses an asset whose new table or namespace name breaks the rule. Every new name, a column's included, must be in Unicode NFC and may not hold a character drawn as nothing (U+034F, a variation selector, a Hangul filler, U+2800), a space other than U+0020, an unassigned or private-use code point, a combining mark with no letter before it, the same mark twice in a row or more than four marks on a letter. Column names keep their visible symbols. Earlier releases accepted such names. Existing names keep working, can be renamed or dropped, and a rebuild re-creates a table under its stored name; a view or external table with such a name cannot be rebuilt under it.
* **security:** A job name in lakana.yaml that starts or ends with a space (any Unicode space) is refused at deploy unless the environment's current project version already has a job of exactly that name; earlier releases accepted it. Such a job keeps deploying where it is deployed; rename it in git to a name without the outer space. A first deploy to another environment refuses it.
* **ui:** GET /api/v1/row-filters and GET /api/v1/column-masks return at most 100 policies per request by default (limit, at most 200), newest first, with the next page's cursor in the X-Next-Cursor header; they returned every match before. Follow X-Next-Cursor, or use the SDK's row_filters.list and column_masks.list, which read every page. Upgrade every lakana SDK and CLI together with the server: an older client reads only the first page.
* **security:** A task token minted with a personal access token now works only while that personal token does. Revoking the personal token also revokes its task tokens, and once it expires or its owner is deactivated they get 401. A script that mints task tokens must keep the personal token it minted them with unrevoked and unexpired for as long as the task tokens are needed. Task tokens minted before the upgrade are not affected and last until their own expiry.
* **security:** A new repository, group, package index or personal access token name that holds a control or format character (such as U+202E) or a line or paragraph separator, or starts or ends with a space, is refused with 422. Secret names now also refuse every format character and outer Unicode spaces, principal names line and paragraph separators and outer spaces, and passkey names line and paragraph separators. Choose the name without the character or the space. Existing names keep working and can be changed, deleted or revoked.
* **policy:** Creating a grant identical to one in force (same principal or group, role or action, and object) is refused with 409 naming the existing grant's id, through the CLI, the SDK and REST; earlier releases made a second copy. A script that creates the same grant on every run must treat the 409 as done. Migration 0080 keeps the oldest of each set of identical grants and revokes the other copies, each with a GRANT_REVOKED audit event (reason duplicate, kept_grant_id); nobody's access changes.
* **catalog:** A new namespace, table, view, artifact or column name that starts or ends with a space (any Unicode space) is refused with 422; earlier releases accepted it. Choose the name without the outer spaces. Existing names keep working, and can be renamed or dropped.
* **query:** SORT BY is refused; write ORDER BY. A view created with SORT BY must be recreated with ORDER BY.
* **catalog:** What a deployed project defines can now only be changed in git; every route refuses alike (REST, CLI, SDK, Iceberg REST): dropping a table, view or artifact a current deployment builds; creating (external, managed, Iceberg createTable) under a name it declares; a person's data write that would create such a table; an Iceberg rename onto or away from such a name; a person's artifact upload under a declared name; an undrop as a different kind or --as onto a declared name; and a person's view create or replace. The refusal names the defining file only to a caller who may read the table. Recover a broken project table with `lakana table rebuild NAME --reason …`. The environment-wide dropped-table list (new), expiring tables, namespaces, orphans and artifacts return at most 100 rows per request; follow the cursor or use the SDK iter. Orphans now also list restorable dropped tables (exists: false), count unreadable dropped tables as hidden, and `lakana orphans` has new kind and state columns. Recovery messages now point to `lakana table rebuild`, and the namespace-delete refusal is reworded. A browser must touch its passkey before a drop, rebuild, artifact drop, artifact version delete or namespace delete.
* **catalog:** An Iceberg client may no longer set or remove a table property whose name starts with lakana., at create or in a commit (422 naming the property). Use another prefix for your own properties; properties a table already has are not touched.
* **security:** A uv.lock whose package-index files lack a strong hash (none, or only MD5), name a file: or other non-http(s) URL, or whose wheelhouse package names a URL is refused at deploy and before every run; deploy again with a lock that pins every file by SHA-256 (from an index that serves hashes, or with the hash added). New secrets must have a name that indexes, repositories and deploy keys can refer to; existing secrets keep theirs. Streamed local storage objects now follow the process umask instead of 0600: run the server and workers with umask 027. lakana grant list shows one access column instead of role and action (JSON unchanged).
* **security:** A view's sql in GET …/tables/{name} (lakana table get), the table list GET …/tables and the two description routes is now shown only to a reader who passes the Defined-in content gate (may read the environment and every table the view reads, none of them a view or a file, no row filter or column mask on any). Others get the view without sql, with content_reason and content_message. Each shown text is audited as SOURCE_VIEWED with view_sql_sha256, and these routes answer 503 when that row cannot be written. Scripts that read a view's sql should handle its absence and print content_message. New namespace, table, column and artifact names that contain an invisible character (Unicode Cf, Zl, Zp, Cc or Cs), which earlier releases accepted, are now refused with a message naming the character; choose a name without it. Existing names keep working.
* **security:** GET …/project-versions/{id} now returns an asset's or a check's SQL only to a reader who passes the Defined-in content gate (no row filter or column mask on any table the file uses, no view, READ_ENVIRONMENT); others get the entry without sql and normalized_sql, with content_reason and content_message. Versions deployed before project files were recorded show their assets' SQL to nobody until the project is deployed again. Deploy a new commit to record the files.
* **catalog:** A deploy now refuses an asset file that contains a control character (NUL, C0 except tab and line feed, DEL, or C1). Remove them from the file, commit, and deploy; the error names the file and line. A deploy no longer expands `$Format:…$` placeholders (`export-subst` in `.gitattributes`) in deployed files; read the deployed commit from Lakana instead (`lakana deployments`, or the commit `lakana table definition` shows).
* **ui:** A reverse proxy on the same host is no longer trusted for X-Forwarded-For and X-Forwarded-Proto by default; set LAKANA_TRUSTED_PROXIES (e.g. ["127.0.0.1"]) to keep real client addresses in audit records and rate limits. With LAKANA_UI__ENABLED=true, browsers must use the public address or a name in LAKANA_UI__ALLOWED_HOSTS (other Host headers get 421), and a proxy must pass the Host header through. See the upgrade notes.

### Features

* **catalog:** artifacts in the web interface ([#662](https://github.com/lakana-labs/lakana/issues/662)) ([ba06cd7](https://github.com/lakana-labs/lakana/commit/ba06cd752bdc62dd4579c9805393debf4d5198f9))
* **catalog:** browse raw/ to choose an external table's location ([#701](https://github.com/lakana-labs/lakana/issues/701)) ([6c9b05b](https://github.com/lakana-labs/lakana/commit/6c9b05bf3d0b1a2ece20b65cea382b4fc05f8039)), closes [#672](https://github.com/lakana-labs/lakana/issues/672)
* **catalog:** git-owned refusals, rebuild, step-up, paged lists and row actions ([a205722](https://github.com/lakana-labs/lakana/commit/a2057228adccfe122d17b93b36c0ef893ecc97c1))
* **catalog:** judge volume against the loads of the same weekday ([#637](https://github.com/lakana-labs/lakana/issues/637)) ([4ab93b6](https://github.com/lakana-labs/lakana/commit/4ab93b69eb44ed8e8899cbea7cf006ec4336a40f)), closes [#565](https://github.com/lakana-labs/lakana/issues/565)
* **catalog:** list every table across environments with search, sorting, owner, last read, health ([#556](https://github.com/lakana-labs/lakana/issues/556)) ([f035a1a](https://github.com/lakana-labs/lakana/commit/f035a1affc728427650ebf2c1f8f2a5f1cdfe288)), closes [#551](https://github.com/lakana-labs/lakana/issues/551)
* **catalog:** name access subjects, health without readers, jobs and connections in lineage ([#583](https://github.com/lakana-labs/lakana/issues/583)) ([316e6b7](https://github.com/lakana-labs/lakana/commit/316e6b72f49eb5a491d1f0f157ed0a721f103d1b))
* **catalog:** namespaces and external tables in the web interface ([#650](https://github.com/lakana-labs/lakana/issues/650)) ([860e0a1](https://github.com/lakana-labs/lakana/commit/860e0a161e4dfb861dea9e49cda1940253fe2cf0))
* **catalog:** preview a table's rows as the viewer and page query results as bounded JSON ([#566](https://github.com/lakana-labs/lakana/issues/566)) ([ba94b01](https://github.com/lakana-labs/lakana/commit/ba94b01bfb2d3afabb60ba8f5a5ad03b6e9d4939))
* **catalog:** purge the rows of an environment whose storage never resolves; uuid merge key ([#598](https://github.com/lakana-labs/lakana/issues/598)) ([bc3c807](https://github.com/lakana-labs/lakana/commit/bc3c807cb3b5baa95272ceef481e33634b05b5dc)), closes [#261](https://github.com/lakana-labs/lakana/issues/261) [#427](https://github.com/lakana-labs/lakana/issues/427) [#584](https://github.com/lakana-labs/lakana/issues/584)
* **catalog:** save a label in its own language, apart from the description's ([#684](https://github.com/lakana-labs/lakana/issues/684)) ([6f9df6c](https://github.com/lakana-labs/lakana/commit/6f9df6cfd5e24598138c60b81b551c2d71be86c8)), closes [#590](https://github.com/lakana-labs/lakana/issues/590)
* **catalog:** show the file that defines a table, and refuse control characters in assets ([41cb653](https://github.com/lakana-labs/lakana/commit/41cb65395a7b0118b68ef69db5004a9ffa353d24))
* **catalog:** table actions, references and catalog views in the web interface ([#634](https://github.com/lakana-labs/lakana/issues/634)) ([bcca720](https://github.com/lakana-labs/lakana/commit/bcca7201ca77a54ec5b4cf51667f84e924e501be))
* **cli:** lakana login through the browser, with --device ([#796](https://github.com/lakana-labs/lakana/issues/796)) ([533af78](https://github.com/lakana-labs/lakana/commit/533af78946d03af1c86327353f28b7f27bfc0d26))
* create service accounts and deactivate people from Settings ([#834](https://github.com/lakana-labs/lakana/issues/834)) ([491bea3](https://github.com/lakana-labs/lakana/commit/491bea374977c79d6712130f2346052fdf3f7e50)), closes [#828](https://github.com/lakana-labs/lakana/issues/828)
* fail the lint on hard-coded text and write numbers in messages for the locale ([#825](https://github.com/lakana-labs/lakana/issues/825)) ([7a5d194](https://github.com/lakana-labs/lakana/commit/7a5d1943f6a63785a397bdbbad8833e422e7dafa)), closes [#59](https://github.com/lakana-labs/lakana/issues/59)
* name each deploy's commit by its subject, and mark only the newest run current ([#797](https://github.com/lakana-labs/lakana/issues/797)) ([30ce8d8](https://github.com/lakana-labs/lakana/commit/30ce8d83105d2bd5551111fc1e22f1ddf8719aaa)), closes [#783](https://github.com/lakana-labs/lakana/issues/783)
* **query:** download a result as CSV or a spreadsheet, and list your queries across environments ([#685](https://github.com/lakana-labs/lakana/issues/685)) ([24d0ba6](https://github.com/lakana-labs/lakana/commit/24d0ba6fe399468b20bccfef92b58d08584a1bfb)), closes [#142](https://github.com/lakana-labs/lakana/issues/142)
* **query:** save queries in the instance and share them with an environment ([#702](https://github.com/lakana-labs/lakana/issues/702)) ([e349fd5](https://github.com/lakana-labs/lakana/commit/e349fd56d2915e6eb25bebcfd0bc14d6d0c8748d))
* **security:** list instance-level grants and show them in a table's Access tab ([#649](https://github.com/lakana-labs/lakana/issues/649)) ([d425cfe](https://github.com/lakana-labs/lakana/commit/d425cfe10cfc8ba4f6488e5f33b4feb2f142bf65)), closes [#600](https://github.com/lakana-labs/lakana/issues/600)
* **server:** a connection's last test and actions, one list across environments, and Test all ([#706](https://github.com/lakana-labs/lakana/issues/706)) ([8433e49](https://github.com/lakana-labs/lakana/commit/8433e4931f14e916ab26eb065b558b78010e20fb))
* **server:** link people to the identity provider, one way in and the token window ([#780](https://github.com/lakana-labs/lakana/issues/780)) ([397568d](https://github.com/lakana-labs/lakana/commit/397568d7a495ce4caaf7e836a868b13e0cf98555))
* **server:** OIDC sign-in flow with shared ID-token verification ([#763](https://github.com/lakana-labs/lakana/issues/763)) ([e49dda0](https://github.com/lakana-labs/lakana/commit/e49dda0386117d2dc1a1ec95b6493be409fd3a37))
* **server:** own tokens, token and task-token lists, server configuration and own grants ([#715](https://github.com/lakana-labs/lakana/issues/715)) ([9d52ea3](https://github.com/lakana-labs/lakana/commit/9d52ea3189ffa6a7439edd4fa8527fdf9ba59f14))
* **server:** the Jobs API: actions, failed runs, runs across environments, where a job reports ([#707](https://github.com/lakana-labs/lakana/issues/707)) ([fdb7aa8](https://github.com/lakana-labs/lakana/commit/fdb7aa80edd5bee3d3027fdf8f61ed83329dd200))
* **ui:** a count, search, filters and Refresh above every list, and the [#791](https://github.com/lakana-labs/lakana/issues/791) review follow-ups ([#794](https://github.com/lakana-labs/lakana/issues/794)) ([ab2bc83](https://github.com/lakana-labs/lakana/commit/ab2bc838bd86affe923dcc98da69deff4306dd6d)), closes [#782](https://github.com/lakana-labs/lakana/issues/782)
* **ui:** a flat Lakana mark, glyphs checked for colour blindness, and the look explained ([#541](https://github.com/lakana-labs/lakana/issues/541)) ([cc563da](https://github.com/lakana-labs/lakana/commit/cc563daa6607f3b0986a22a2ce882850b8daa3e3)), closes [#502](https://github.com/lakana-labs/lakana/issues/502) [#503](https://github.com/lakana-labs/lakana/issues/503) [#504](https://github.com/lakana-labs/lakana/issues/504) [#505](https://github.com/lakana-labs/lakana/issues/505)
* **ui:** a job's page, a run and a task with its live log ([#716](https://github.com/lakana-labs/lakana/issues/716)) ([0c33876](https://github.com/lakana-labs/lakana/commit/0c338764b2c3a4067f4f2d155a51dc978e641b2f))
* **ui:** a New query action in Queries, and Delete leaves an empty editor ([#800](https://github.com/lakana-labs/lakana/issues/800)) ([964fc31](https://github.com/lakana-labs/lakana/commit/964fc3137aa754636d6ebf3ff96e711b4dad1950)), closes [#788](https://github.com/lakana-labs/lakana/issues/788)
* **ui:** Access › Row filters & masks and Access file ([22764b0](https://github.com/lakana-labs/lakana/commit/22764b0525d5c7a35df587bc66833210c928b68d))
* **ui:** Access › Tokens and Secrets, and one's own API tokens ([#727](https://github.com/lakana-labs/lakana/issues/727)) ([dfdba8e](https://github.com/lakana-labs/lakana/commit/dfdba8ece7c503faa9ae63d6759829b241e55cc3))
* **ui:** an audit log view in Settings ([#835](https://github.com/lakana-labs/lakana/issues/835)) ([0b73d29](https://github.com/lakana-labs/lakana/commit/0b73d29a1f090bf7d009b435a2709560377ac823))
* **ui:** CI trust rules in Settings and a deployment's run-as account ([#836](https://github.com/lakana-labs/lakana/issues/836)) ([8b98fa7](https://github.com/lakana-labs/lakana/commit/8b98fa7cf7781e2577b4ffe19ab552a59d87417a)), closes [#829](https://github.com/lakana-labs/lakana/issues/829)
* **ui:** final tour texts, a guide link on every step, reduced-motion and OIDC checks ([#812](https://github.com/lakana-labs/lakana/issues/812)) ([7fedbb9](https://github.com/lakana-labs/lakana/commit/7fedbb97d63c82db1592c2564c4f7aa406205e7b)), closes [#18](https://github.com/lakana-labs/lakana/issues/18)
* **ui:** give every dialog a close button in its top corner ([#861](https://github.com/lakana-labs/lakana/issues/861)) ([af41493](https://github.com/lakana-labs/lakana/commit/af41493a847d7b6209cb7b8ba8fd2ba88a6055f3)), closes [#855](https://github.com/lakana-labs/lakana/issues/855)
* **ui:** Groups, Grants and What I may do in Settings › Access ([#723](https://github.com/lakana-labs/lakana/issues/723)) ([c878d5a](https://github.com/lakana-labs/lakana/commit/c878d5aa202f8763b255b43149da5b57a954701f))
* **ui:** Home, the first-sign-in tour, Help, profile pictures and connecting a repository ([#545](https://github.com/lakana-labs/lakana/issues/545)) ([e19710f](https://github.com/lakana-labs/lakana/commit/e19710f3d2a52544bd6b0ea2d09c76a882ee39ff))
* **ui:** Home's attention panel groups failures, shows the newest five and opens each one ([#795](https://github.com/lakana-labs/lakana/issues/795)) ([2ed492c](https://github.com/lakana-labs/lakana/commit/2ed492c87150c03a754ecece8b4376eee1a0ab4e)), closes [#785](https://github.com/lakana-labs/lakana/issues/785)
* **ui:** name pickers for Add filter or mask's Name and the Row filters and Grants filters ([#807](https://github.com/lakana-labs/lakana/issues/807)) ([ea95de9](https://github.com/lakana-labs/lakana/commit/ea95de95afc0ddb35ca7378d84dcf31993490219)), closes [#802](https://github.com/lakana-labs/lakana/issues/802)
* **ui:** one compact density, full-width screens and an alignment pass ([#791](https://github.com/lakana-labs/lakana/issues/791)) ([6c21a5b](https://github.com/lakana-labs/lakana/commit/6c21a5b85a2e0bcb7727da052500c1fd72197af4)), closes [#782](https://github.com/lakana-labs/lakana/issues/782)
* **ui:** open a name picker's list on a click into the field ([#862](https://github.com/lakana-labs/lakana/issues/862)) ([69f1f9e](https://github.com/lakana-labs/lakana/commit/69f1f9e05442a7109557c5e09013e7603cb42058)), closes [#857](https://github.com/lakana-labs/lakana/issues/857)
* **ui:** pick principals and tables from suggestions instead of typing them ([#801](https://github.com/lakana-labs/lakana/issues/801)) ([057a5f1](https://github.com/lakana-labs/lakana/commit/057a5f173898e39ca316969339f5571b3766fb2e)), closes [#784](https://github.com/lakana-labs/lakana/issues/784)
* **ui:** reach Connect a repository from Settings and show a pending sign on waiting buttons ([#549](https://github.com/lakana-labs/lakana/issues/549)) ([c013617](https://github.com/lakana-labs/lakana/commit/c013617d949ddcc90272c213cbba4933c160743a)), closes [#547](https://github.com/lakana-labs/lakana/issues/547) [#548](https://github.com/lakana-labs/lakana/issues/548)
* **ui:** Settings › Environments ([#734](https://github.com/lakana-labs/lakana/issues/734)) ([fe5dc2f](https://github.com/lakana-labs/lakana/commit/fe5dc2f75e15e969c963238432cd76a0f9afe95f))
* **ui:** Settings › Sign-in and Configuration ([#741](https://github.com/lakana-labs/lakana/issues/741)) ([8c3e11f](https://github.com/lakana-labs/lakana/commit/8c3e11f591d8096a8ba7b85d56b629a4005f1bab))
* **ui:** Settings › Status and Repositories ([#731](https://github.com/lakana-labs/lakana/issues/731)) ([006235e](https://github.com/lakana-labs/lakana/commit/006235e7a30fa922a929ddab9051f0857f97b9ec))
* **ui:** show that a job is waiting to start, in All jobs, on its page and in Runs ([#799](https://github.com/lakana-labs/lakana/issues/799)) ([88aeef3](https://github.com/lakana-labs/lakana/commit/88aeef3c1262323696398c834245775199900d67)), closes [#786](https://github.com/lakana-labs/lakana/issues/786)
* **ui:** sign in through the identity provider ([#805](https://github.com/lakana-labs/lakana/issues/805)) ([9c29b42](https://github.com/lakana-labs/lakana/commit/9c29b420cd788c4aa72a4f6d66fef70579aed9f4)), closes [#32](https://github.com/lakana-labs/lakana/issues/32)
* **ui:** sign in to the web interface with passkeys, invites and recovery links ([c252373](https://github.com/lakana-labs/lakana/commit/c25237316bee26ee2562b6e519250cf1ef717db7))
* **ui:** sort lists by every column ([#866](https://github.com/lakana-labs/lakana/issues/866)) ([5abae79](https://github.com/lakana-labs/lakana/commit/5abae79eac7d7224afb6c7054b90c09872085353)), closes [#856](https://github.com/lakana-labs/lakana/issues/856)
* **ui:** sort the long lists by a column, on the server ([#803](https://github.com/lakana-labs/lakana/issues/803)) ([cb86888](https://github.com/lakana-labs/lakana/commit/cb86888da6144f0206de63244eecedbbd9073be8)), closes [#787](https://github.com/lakana-labs/lakana/issues/787)
* **ui:** the Catalog: find a table by place, name or column, sorted, with health at a glance ([#570](https://github.com/lakana-labs/lakana/issues/570)) ([e4d9377](https://github.com/lakana-labs/lakana/commit/e4d93772590fd15bc1636476163b8703e8d763b2))
* **ui:** the Connections screen ([#714](https://github.com/lakana-labs/lakana/issues/714)) ([b544063](https://github.com/lakana-labs/lakana/commit/b54406385e195dbfc4b70c8b437c5428d3649a53)), closes [#699](https://github.com/lakana-labs/lakana/issues/699)
* **ui:** the first part of the web interface: gates, Still Water shell, served behind a setting ([#508](https://github.com/lakana-labs/lakana/issues/508)) ([a619e1f](https://github.com/lakana-labs/lakana/commit/a619e1f506f0988ff95076a7cce678c0e9bc7cf2)), closes [#481](https://github.com/lakana-labs/lakana/issues/481)
* **ui:** the Jobs list — running now, failed, all jobs ([#717](https://github.com/lakana-labs/lakana/issues/717)) ([39ae65d](https://github.com/lakana-labs/lakana/commit/39ae65d206941f0726373f4aa707a603fe52b610))
* **ui:** the Queries screen ([#704](https://github.com/lakana-labs/lakana/issues/704)) ([2cadb12](https://github.com/lakana-labs/lakana/commit/2cadb128e175d953c50d082a4716c088f843a405)), closes [#58](https://github.com/lakana-labs/lakana/issues/58)
* **ui:** the Runs and Deploys tabs, and Roll back to this… ([#721](https://github.com/lakana-labs/lakana/issues/721)) ([9a4316b](https://github.com/lakana-labs/lakana/commit/9a4316bc2d4a0b316b7beb163e912305778e68e2))
* **ui:** the Settings frame, with Access inside it ([#712](https://github.com/lakana-labs/lakana/issues/712)) ([7dabf51](https://github.com/lakana-labs/lakana/commit/7dabf51aa53c1a3191b4a32fb779bc2c9c8a3b3b))
* **ui:** the table page: Overview, Columns, editing, Defined in and Preview ([#595](https://github.com/lakana-labs/lakana/issues/595)) ([a05ceed](https://github.com/lakana-labs/lakana/commit/a05ceed976435eb1b93c97651648eb8fb0d87a54))
* **ui:** the table page's Lineage, Health and Access tabs ([#601](https://github.com/lakana-labs/lakana/issues/601)) ([f4f7a0d](https://github.com/lakana-labs/lakana/commit/f4f7a0d65e12f006bb1b0fcd735c1732e6839230))
* **ui:** undeploy a repository from Jobs › Deploys ([#837](https://github.com/lakana-labs/lakana/issues/837)) ([96c1679](https://github.com/lakana-labs/lakana/commit/96c167930e96f5a9f08888a4dab49b902841492a)), closes [#830](https://github.com/lakana-labs/lakana/issues/830)
* **worker:** record which connection a task failure concerns, and show it on Connections ([#764](https://github.com/lakana-labs/lakana/issues/764)) ([b7cf0ce](https://github.com/lakana-labs/lakana/commit/b7cf0cefbe52a654e912309e430cdb17fbace4ed)), closes [#705](https://github.com/lakana-labs/lakana/issues/705)


### Bug Fixes

* ask for a passkey touch before deleting leftover directories ([#740](https://github.com/lakana-labs/lakana/issues/740)) ([698da0c](https://github.com/lakana-labs/lakana/commit/698da0c25c2032c1c4d4511d10c0288632e9a243)), closes [#735](https://github.com/lakana-labs/lakana/issues/735)
* audit each personal token bootstrap recovery revokes ([#759](https://github.com/lakana-labs/lakana/issues/759)) ([a65aada](https://github.com/lakana-labs/lakana/commit/a65aada952a07dbdc5bd1353a2e0b4d5cd6dd755)), closes [#720](https://github.com/lakana-labs/lakana/issues/720)
* **audit:** show the stored type of an unknown audit event in lakana audit list ([#629](https://github.com/lakana-labs/lakana/issues/629)) ([7288165](https://github.com/lakana-labs/lakana/commit/7288165d038f4218937fcae1b15deff27eb727e7)), closes [#628](https://github.com/lakana-labs/lakana/issues/628)
* **catalog:** deep namespaces in lineage and deploys; table list health, capped, sorts, case ([#594](https://github.com/lakana-labs/lakana/issues/594)) ([d29083c](https://github.com/lakana-labs/lakana/commit/d29083cdb936675f933bb8d8f018206f49908baa)), closes [#564](https://github.com/lakana-labs/lakana/issues/564) [#557](https://github.com/lakana-labs/lakana/issues/557)
* **catalog:** refuse a space at the start or end of a new name ([7bf435d](https://github.com/lakana-labs/lakana/commit/7bf435dad998cacd2737b3f8d461be97d2e762f7))
* **catalog:** reserve lakana.* properties, batch the content gate, lighter commit checks ([e50e8a6](https://github.com/lakana-labs/lakana/commit/e50e8a69cc1ad9708301e86637974ad535ca6f81))
* **ci:** confirm a flagged slow test by the fastest of three solo runs ([#554](https://github.com/lakana-labs/lakana/issues/554)) ([5c45c7b](https://github.com/lakana-labs/lakana/commit/5c45c7b99f6fa54855f3ba6effff0bda2eeadf7f)), closes [#550](https://github.com/lakana-labs/lakana/issues/550)
* **ci:** remeasure each package's slow-test candidates in a pytest process of its own ([#523](https://github.com/lakana-labs/lakana/issues/523)) ([7b53846](https://github.com/lakana-labs/lakana/commit/7b5384691dad3e8195bde03d62e40110ea258fab))
* **ci:** stop the slow-test ratchet failing pull requests by chance ([#747](https://github.com/lakana-labs/lakana/issues/747)) ([00f22bb](https://github.com/lakana-labs/lakana/commit/00f22bb4b6a8651812509253168ddf897244650e)), closes [#725](https://github.com/lakana-labs/lakana/issues/725)
* **ci:** warm each re-measured slow-test candidate up with a test that shares its fixtures ([#526](https://github.com/lakana-labs/lakana/issues/526)) ([1663c9d](https://github.com/lakana-labs/lakana/commit/1663c9d65ec0926cdb400d31428ad8f655412f5c))
* **cli:** open the local sign-in link itself in the browser, valid for 60 seconds ([#535](https://github.com/lakana-labs/lakana/issues/535)) ([2143aeb](https://github.com/lakana-labs/lakana/commit/2143aeb49b9f34c806a35ae1436f77bc4c92344b))
* compare docs example output regardless of where a line wraps ([aeaacda](https://github.com/lakana-labs/lakana/commit/aeaacda7084b83ba4ff3647fa66c5926ce0f18d9))
* dim a disabled menu item and say why Drop is off ([#670](https://github.com/lakana-labs/lakana/issues/670)) ([66fa651](https://github.com/lakana-labs/lakana/commit/66fa65160e08998b02a6991e01e5d33a5a8c9853))
* do not read a reserved word after an unfinished AS as the alias ([#762](https://github.com/lakana-labs/lakana/issues/762)) ([6bfa081](https://github.com/lakana-labs/lakana/commit/6bfa081d99230fa63a62d2610999a095436b890c)), closes [#757](https://github.com/lakana-labs/lakana/issues/757)
* **docs:** hide uv's package count when comparing example output ([#537](https://github.com/lakana-labs/lakana/issues/537)) ([0cd1a1c](https://github.com/lakana-labs/lakana/commit/0cd1a1c7049eeba2f597e8a33b3bdead1a90ca54))
* **docs:** ignore table padding that masked values leave behind in output blocks ([#633](https://github.com/lakana-labs/lakana/issues/633)) ([1f0d76c](https://github.com/lakana-labs/lakana/commit/1f0d76cfa176fc6947a974300695d44c0440cef1))
* draw the environment choices of Dropped, Expiring and Orphans as buttons ([#671](https://github.com/lakana-labs/lakana/issues/671)) ([1a89756](https://github.com/lakana-labs/lakana/commit/1a89756785f4b68932f05d8c29a6284bdfb464e3))
* fail a Python package whose licence is unknown unless it is listed ([#693](https://github.com/lakana-labs/lakana/issues/693)) ([7deecd5](https://github.com/lakana-labs/lakana/commit/7deecd57e2b76aa326706bb90bc7be5fe5108d0c)), closes [#683](https://github.com/lakana-labs/lakana/issues/683)
* judge a parse at the nesting limit the same wherever the fuzzer's stack stands ([#758](https://github.com/lakana-labs/lakana/issues/758)) ([9599eb7](https://github.com/lakana-labs/lakana/commit/9599eb7259111cae7e5937b2afc202e71486bdcd)), closes [#733](https://github.com/lakana-labs/lakana/issues/733)
* keep paging the namespace list when a namespace path is long ([#806](https://github.com/lakana-labs/lakana/issues/806)) ([c578f77](https://github.com/lakana-labs/lakana/commit/c578f774933843b4054ccf40cad46c8a0f9539d7)), closes [#804](https://github.com/lakana-labs/lakana/issues/804)
* leave the passkey step out of Get started for a person linked to the identity provider ([#818](https://github.com/lakana-labs/lakana/issues/818)) ([4c4b3bf](https://github.com/lakana-labs/lakana/commit/4c4b3bfd94d276468f4f3b8519530cb54a510975)), closes [#813](https://github.com/lakana-labs/lakana/issues/813)
* let banners span their column and keep the sign-in heading's ring clear of text ([#824](https://github.com/lakana-labs/lakana/issues/824)) ([77d3629](https://github.com/lakana-labs/lakana/commit/77d36292b15129cdeee34eaad6a274204f0dcd36)), closes [#820](https://github.com/lakana-labs/lakana/issues/820) [#821](https://github.com/lakana-labs/lakana/issues/821)
* let the pointer reach the Catalog views' times and links; facts and row buttons on one line ([#675](https://github.com/lakana-labs/lakana/issues/675)) ([52bd268](https://github.com/lakana-labs/lakana/commit/52bd2680c7c392cc78c085f4a18dd75bca749f97))
* list a repository's host keys as OpenSSH reads them ([#748](https://github.com/lakana-labs/lakana/issues/748)) ([631b3f8](https://github.com/lakana-labs/lakana/commit/631b3f8d880f16a9db5cb7ae73e0b972167a9597)), closes [#732](https://github.com/lakana-labs/lakana/issues/732)
* log why an OIDC sign-in failed at the token endpoint or in the provider's metadata ([#811](https://github.com/lakana-labs/lakana/issues/811)) ([4895a3e](https://github.com/lakana-labs/lakana/commit/4895a3e53ddbe4e3059e1cba075338eb1b314bff)), closes [#810](https://github.com/lakana-labs/lakana/issues/810)
* mark due rows and offer Change storage after changes in the same visit ([#746](https://github.com/lakana-labs/lakana/issues/746)) ([e80a206](https://github.com/lakana-labs/lakana/commit/e80a206265b012c3349d1f9dfef89ba677bf76c1)), closes [#736](https://github.com/lakana-labs/lakana/issues/736)
* **policy:** refuse a grant that already exists ([c509f18](https://github.com/lakana-labs/lakana/commit/c509f18a97aca45b7ad8b0bc8d0a63cff62f406a))
* **query:** run a query whose union branches name a column differently ([f23dc34](https://github.com/lakana-labs/lakana/commit/f23dc343046bf42149e88e0c67cadfd4eb0659b0))
* read the names of a page of deploys in one statement each ([#765](https://github.com/lakana-labs/lakana/issues/765)) ([6254c5c](https://github.com/lakana-labs/lakana/commit/6254c5c5d9d67604c158695ab5ba3d59b0ce791e)), closes [#708](https://github.com/lakana-labs/lakana/issues/708)
* refuse an undeploy while a deploy or rollback of the repository is queued ([#839](https://github.com/lakana-labs/lakana/issues/839)) ([1584514](https://github.com/lakana-labs/lakana/commit/15845144aa1b9119b3d67616fc85089f563b57b5)), closes [#838](https://github.com/lakana-labs/lakana/issues/838)
* say that a deactivated account stays deactivated ([#864](https://github.com/lakana-labs/lakana/issues/864)) ([b313431](https://github.com/lakana-labs/lakana/commit/b313431442aef42eaee32026323758c701d8effe)), closes [#852](https://github.com/lakana-labs/lakana/issues/852)
* **security:** a task token ends with the personal token that minted it ([33087e1](https://github.com/lakana-labs/lakana/commit/33087e144365f2736d5d91c86d8af84217da2acf))
* **security:** count a link to another OIDC issuer as no link ([#814](https://github.com/lakana-labs/lakana/issues/814)) ([454aab4](https://github.com/lakana-labs/lakana/commit/454aab404a5cff0a46af0505e698f2de9519a5a3)), closes [#809](https://github.com/lakana-labs/lakana/issues/809)
* **security:** current base images, patched zlib, no pip in the server image ([#514](https://github.com/lakana-labs/lakana/issues/514)) ([1b1ee42](https://github.com/lakana-labs/lakana/commit/1b1ee422bb49fdfaffe8aa8a151781c0acc22102))
* **security:** let a sign-in start answer at once while the provider is fetched ([#865](https://github.com/lakana-labs/lakana/issues/865)) ([144ce55](https://github.com/lakana-labs/lakana/commit/144ce5519560b9a7172b8b4b9c120bf2c45c39a5))
* **security:** never reach Azure WireServer, lock tables in id order, name metadata readers ([#585](https://github.com/lakana-labs/lakana/issues/585)) ([4332ac5](https://github.com/lakana-labs/lakana/commit/4332ac5a77ee00a757506b614a5fa72624d1911c)), closes [#543](https://github.com/lakana-labs/lakana/issues/543) [#558](https://github.com/lakana-labs/lakana/issues/558) [#487](https://github.com/lakana-labs/lakana/issues/487)
* **security:** no-follow local writes, pinned lock files, artifact descriptors, CLI tidy-ups ([f7b27b8](https://github.com/lakana-labs/lakana/commit/f7b27b889ed57f51459e6f03b5e127465d884849))
* **security:** refuse hidden characters and outer spaces in new repository and other names ([beed994](https://github.com/lakana-labs/lakana/commit/beed99496fc92a1d0823cd1193f0361e5d147518))
* **security:** refuse look-alike characters in new names ([400cddc](https://github.com/lakana-labs/lakana/commit/400cddcb77e571701cae45a78b4f7e1c6645da6d))
* **security:** refuse outer spaces in new job names, keep deployed ones deploying ([b8c00a9](https://github.com/lakana-labs/lakana/commit/b8c00a9845836a9d1336aff05f661a8e9dbb7788))
* **security:** say on Lakana's own page when the identity provider is down ([#863](https://github.com/lakana-labs/lakana/issues/863)) ([7e335e6](https://github.com/lakana-labs/lakana/commit/7e335e6494d607058b70feac08e2fd61def75935)), closes [#854](https://github.com/lakana-labs/lakana/issues/854)
* **security:** say to add a passkey when step-up finds none ([#647](https://github.com/lakana-labs/lakana/issues/647)) ([3aa3ec4](https://github.com/lakana-labs/lakana/commit/3aa3ec4d1885af4352ff86311989265049532bd8)), closes [#632](https://github.com/lakana-labs/lakana/issues/632)
* **security:** scan task images and drop their pip; offline image list; macOS task cleanup ([#624](https://github.com/lakana-labs/lakana/issues/624)) ([154bf23](https://github.com/lakana-labs/lakana/commit/154bf2399641d77c85e40d437e7ac1eb93872794)), closes [#492](https://github.com/lakana-labs/lakana/issues/492) [#515](https://github.com/lakana-labs/lakana/issues/515) [#166](https://github.com/lakana-labs/lakana/issues/166)
* **security:** serialise every change that lowers the administrator count ([#760](https://github.com/lakana-labs/lakana/issues/760)) ([687cc6b](https://github.com/lakana-labs/lakana/commit/687cc6bf76acfc0256b4b50a40ff1bc4e5638279)), closes [#724](https://github.com/lakana-labs/lakana/issues/724)
* **security:** step-up before an environment purge; unknown audit types; one-batch table list ([#627](https://github.com/lakana-labs/lakana/issues/627)) ([c3a52e0](https://github.com/lakana-labs/lakana/commit/c3a52e0eec1f6e6411ecd3c8a085e638ba278f9c)), closes [#619](https://github.com/lakana-labs/lakana/issues/619) [#613](https://github.com/lakana-labs/lakana/issues/613) [#622](https://github.com/lakana-labs/lakana/issues/622)
* **security:** treat an empty LAKANA_OIDC__ setting as not set ([f3e72c9](https://github.com/lakana-labs/lakana/commit/f3e72c93430bf4614211d751bf5343ff69a65f7b))
* **security:** version SQL behind the Defined-in gate, setup links bound to their token, whoami ([1b4be82](https://github.com/lakana-labs/lakana/commit/1b4be82afb0f4daa2a8a19184a4f797ec302130f))
* **security:** view SQL and check rows behind the content gate, file refs, names ([2b813ae](https://github.com/lakana-labs/lakana/commit/2b813aeb03e627b181877023f4bc61533aeeacb6))
* show a dash and "Not measured" for an attempt's unmeasured figures ([#751](https://github.com/lakana-labs/lakana/issues/751)) ([f726216](https://github.com/lakana-labs/lakana/commit/f726216f2e21a6b033da439edb981e47e2f17664)), closes [#738](https://github.com/lakana-labs/lakana/issues/738)
* stop an environment's reads before it is deleted, so no 404 is logged ([#777](https://github.com/lakana-labs/lakana/issues/777)) ([7889ec1](https://github.com/lakana-labs/lakana/commit/7889ec19fe29b3e60407c82b406aa3609f1131cd)), closes [#755](https://github.com/lakana-labs/lakana/issues/755)
* the held rollback button's ring, the Repository menu and who paused a schedule ([#826](https://github.com/lakana-labs/lakana/issues/826)) ([3d1dded](https://github.com/lakana-labs/lakana/commit/3d1dded2480fb6051d661e8d776e0163b0b97bb5)), closes [#698](https://github.com/lakana-labs/lakana/issues/698)
* **ui:** a full-width dense preview grid, fitted lineage boxes, readable health, round-2 fixes ([#618](https://github.com/lakana-labs/lakana/issues/618)) ([162769d](https://github.com/lakana-labs/lakana/commit/162769d2cfe2fb057b8320cbbe102199a68ab313))
* **ui:** a softer light theme, a gentle theme switch and a centred search, from the first review ([#513](https://github.com/lakana-labs/lakana/issues/513)) ([3fd7571](https://github.com/lakana-labs/lakana/commit/3fd7571a4da59418c9ebcf32f7d35ba152a7a024))
* **ui:** a wider Catalog, dark scrollbars, compact lists and flat panels on the table page ([#603](https://github.com/lakana-labs/lakana/issues/603)) ([4031742](https://github.com/lakana-labs/lakana/commit/4031742ef495e5213662173b73f484a4027fa0e3))
* **ui:** breadcrumbs, readable sessions and clearer recovery and CLI errors from the sign-in review ([#539](https://github.com/lakana-labs/lakana/issues/539)) ([7fa0d00](https://github.com/lakana-labs/lakana/commit/7fa0d00e7af4fef7f9be985a02d436ed64761544))
* **ui:** close the gaps the artifacts review left in the Versions tab ([#676](https://github.com/lakana-labs/lakana/issues/676)) ([a1bd44a](https://github.com/lakana-labs/lakana/commit/a1bd44afb635af21335c160bcb971b0b26af96d1)), closes [#663](https://github.com/lakana-labs/lakana/issues/663)
* **ui:** complete bare column names, and the Queries follow-ups of [#700](https://github.com/lakana-labs/lakana/issues/700) ([#752](https://github.com/lakana-labs/lakana/issues/752)) ([c6e48c7](https://github.com/lakana-labs/lakana/commit/c6e48c7bb16b2b1b35f25f74a4756958796481b3)), closes [#737](https://github.com/lakana-labs/lakana/issues/737)
* **ui:** follow-ups from the namespaces and external tables PR ([#666](https://github.com/lakana-labs/lakana/issues/666)) ([5e77e6f](https://github.com/lakana-labs/lakana/commit/5e77e6f8229d80ad5e798e91c1eb9aeeab61047e)), closes [#651](https://github.com/lakana-labs/lakana/issues/651)
* **ui:** keep a connection's secret values out of the page's HTML ([#729](https://github.com/lakana-labs/lakana/issues/729)) ([5e74597](https://github.com/lakana-labs/lakana/commit/5e74597422b25e5db4d3d712a5819844b7afb47d)), closes [#728](https://github.com/lakana-labs/lakana/issues/728)
* **ui:** keep a person signed in on a failed session read, and the [#700](https://github.com/lakana-labs/lakana/issues/700) follow-ups ([#761](https://github.com/lakana-labs/lakana/issues/761)) ([2d93a54](https://github.com/lakana-labs/lakana/commit/2d93a54c61f95065ea94e4a7190e462d84beb304)), closes [#753](https://github.com/lakana-labs/lakana/issues/753)
* **ui:** keep the focus in a list section while its question is open ([#817](https://github.com/lakana-labs/lakana/issues/817)) ([487b947](https://github.com/lakana-labs/lakana/commit/487b947fcc24ec4878c841162ee6c7d0a4c34b48)), closes [#816](https://github.com/lakana-labs/lakana/issues/816)
* **ui:** mark hidden characters in Connect a repository's host keys, deploy keys, notes and check sentences, and in a search hit's language and unknown field ([89c96f5](https://github.com/lakana-labs/lakana/commit/89c96f521360b76daa777a3ad6ee55bf2a245b6a))
* **ui:** name the weekday of a weekday volume band on the Health tab ([#659](https://github.com/lakana-labs/lakana/issues/659)) ([7739d05](https://github.com/lakana-labs/lakana/commit/7739d05ed291fd77bb11d09dd91c5fe1278b2a90)), closes [#638](https://github.com/lakana-labs/lakana/issues/638)
* **ui:** Queries width, Runs tab history, protected marks, tour wording ([#743](https://github.com/lakana-labs/lakana/issues/743)) ([e34c1d2](https://github.com/lakana-labs/lakana/commit/e34c1d2fc794e363653dd91974d3d0d8a43a10a0))
* **ui:** Runs tab opens on the remembered environment; quick filter changes no longer lost ([#750](https://github.com/lakana-labs/lakana/issues/750)) ([b76e8c9](https://github.com/lakana-labs/lakana/commit/b76e8c9524a08142f8342bf954a3e16a29471a43)), closes [#744](https://github.com/lakana-labs/lakana/issues/744)
* **ui:** say how to add a second passkey when the browser already holds one ([#540](https://github.com/lakana-labs/lakana/issues/540)) ([86aea63](https://github.com/lakana-labs/lakana/commit/86aea63b6fbec104e78e586419b40531424b1ea6))
* **ui:** show hidden characters in catalog names as visible marks ([#665](https://github.com/lakana-labs/lakana/issues/665)) ([789be98](https://github.com/lakana-labs/lakana/commit/789be989b5edd12f8a66f6b9ffe2ce9ee004c8a3)), closes [#593](https://github.com/lakana-labs/lakana/issues/593)
* **ui:** show the operator's command for a former administrator ([#648](https://github.com/lakana-labs/lakana/issues/648)) ([227d4ba](https://github.com/lakana-labs/lakana/commit/227d4baf6b2283af8a2710efe2ecfd5382befcb1)), closes [#518](https://github.com/lakana-labs/lakana/issues/518)
* **ui:** word times to come, so Expiring says "in 26 days" ([#661](https://github.com/lakana-labs/lakana/issues/661)) ([d528b0d](https://github.com/lakana-labs/lakana/commit/d528b0de2e9638b87b6735b6ca2a00ad5e5a3445)), closes [#655](https://github.com/lakana-labs/lakana/issues/655)
* **worker:** take no query or deploy that a poll reads after a drain was signalled ([#531](https://github.com/lakana-labs/lakana/issues/531)) ([1baeb91](https://github.com/lakana-labs/lakana/commit/1baeb91e3aaf1948a039da09124a6a87cfe2845e))


### Performance Improvements

* **query:** page saved-query lists in the database, without their SQL ([#779](https://github.com/lakana-labs/lakana/issues/779)) ([a258246](https://github.com/lakana-labs/lakana/commit/a25824606171d3183de0f1683a88331c829b6233)), closes [#692](https://github.com/lakana-labs/lakana/issues/692)


### Documentation

* an accessibility statement for the web interface ([#833](https://github.com/lakana-labs/lakana/issues/833)) ([1e00fbf](https://github.com/lakana-labs/lakana/commit/1e00fbf92228f60a714feeeb71243d4994ba9019)), closes [#60](https://github.com/lakana-labs/lakana/issues/60)
* an API reference per command group, REST area and SDK resource ([#656](https://github.com/lakana-labs/lakana/issues/656)) ([ee2dca9](https://github.com/lakana-labs/lakana/commit/ee2dca9a281a50bb377cbeb3c497833ec28c7f8e))
* no public beta; release candidates before v1.0.0 ([#572](https://github.com/lakana-labs/lakana/issues/572)) ([d2ae0e1](https://github.com/lakana-labs/lakana/commit/d2ae0e1c1a06e05b55795ee3f2a60733ada67dc9))
* notes for 0.23.0 ([#867](https://github.com/lakana-labs/lakana/issues/867)) ([be8fbd6](https://github.com/lakana-labs/lakana/commit/be8fbd6a30f894ebc0423a7e86accf2446b7984a))
* sign in through Keycloak or Entra ID, and bring a team onto single sign-on ([#808](https://github.com/lakana-labs/lakana/issues/808)) ([be127fb](https://github.com/lakana-labs/lakana/commit/be127fbe4fb57facd666ad6d4a829c699078ad22)), closes [#32](https://github.com/lakana-labs/lakana/issues/32)
* six tabs, a home page that says what Lakana is, and a Learn page ([#653](https://github.com/lakana-labs/lakana/issues/653)) ([8eb7a67](https://github.com/lakana-labs/lakana/commit/8eb7a67dff3968bb3b4c66c3e61beb27815c0ab7))
* the documentation site in Still Water, light and dark ([#636](https://github.com/lakana-labs/lakana/issues/636)) ([2b64aa4](https://github.com/lakana-labs/lakana/commit/2b64aa4fea009bc07d4de60699cc0d616820f523))
* the web interface preview shows Home and the Catalog ([#664](https://github.com/lakana-labs/lakana/issues/664)) ([d356547](https://github.com/lakana-labs/lakana/commit/d356547e070b07bb24f8acc3798b3a9b1ec4b4eb))
* tie 41 more output blocks to the examples that print them ([#626](https://github.com/lakana-labs/lakana/issues/626)) ([78b770b](https://github.com/lakana-labs/lakana/commit/78b770bc7e0e34a7db0f7c58b5080a6d9bd5011f)), closes [#265](https://github.com/lakana-labs/lakana/issues/265)


### Dependencies

* bump alpine digest in /packages/lakana-worker/tests/sshd ([#573](https://github.com/lakana-labs/lakana/issues/573)) ([f925328](https://github.com/lakana-labs/lakana/commit/f925328d6bf478b4be5d731ff7f5236b2ef789c9))
* bump astral-sh/uv from 0.13.7 to 0.13.8 in the images group across 1 directory ([#602](https://github.com/lakana-labs/lakana/issues/602)) ([b4e87ba](https://github.com/lakana-labs/lakana/commit/b4e87ba8ad8b010191117d7418086bc2505d2c5c))
* bump astral-sh/uv from 0.13.8 to 0.13.9 in the images group ([#766](https://github.com/lakana-labs/lakana/issues/766)) ([b0c9d84](https://github.com/lakana-labs/lakana/commit/b0c9d84c89a32fb5bc3feae984fdc538b3b7b1db))
* bump duckdb from 2.0.0 to 2.0.1 ([#793](https://github.com/lakana-labs/lakana/issues/793)) ([5296f93](https://github.com/lakana-labs/lakana/commit/5296f93d53666a9ebcae4b262f07c625d0d91cdf))
* bump pydantic-settings from 2.16.2 to 2.16.3 in the python group ([#689](https://github.com/lakana-labs/lakana/issues/689)) ([ba801d5](https://github.com/lakana-labs/lakana/commit/ba801d52ff1132128fc2a0067a48dedcfb027231))
* bump ruff from 0.17.3 to 0.17.4 ([#529](https://github.com/lakana-labs/lakana/issues/529)) ([225ab27](https://github.com/lakana-labs/lakana/commit/225ab27f269cfa80acdbd149bcd66a8bc1f47139))
* bump ruff from 0.17.4 to 0.17.5 ([#644](https://github.com/lakana-labs/lakana/issues/644)) ([84ea37e](https://github.com/lakana-labs/lakana/commit/84ea37e5a62eca15ef745ab27a22b3848a9193b7))
* bump ruff from 0.17.5 to 0.17.6 ([#851](https://github.com/lakana-labs/lakana/issues/851)) ([e825035](https://github.com/lakana-labs/lakana/commit/e8250356b8fd782523ad23577500edf59f29c8f6))
* bump the images group with 2 updates ([#841](https://github.com/lakana-labs/lakana/issues/841)) ([282c813](https://github.com/lakana-labs/lakana/commit/282c81394c8671fadd3e685f956b8ae8887ac26e))
* bump the python group across 1 directory with 2 updates ([#521](https://github.com/lakana-labs/lakana/issues/521)) ([8269353](https://github.com/lakana-labs/lakana/commit/826935386d464e4665118a878403e68f489f0d03))
* bump the python group across 1 directory with 2 updates ([#781](https://github.com/lakana-labs/lakana/issues/781)) ([1e1c17f](https://github.com/lakana-labs/lakana/commit/1e1c17f806619c9273a5f665c466a5a27da27e0c))
* bump the python group across 1 directory with 5 updates ([#849](https://github.com/lakana-labs/lakana/issues/849)) ([bdcaa34](https://github.com/lakana-labs/lakana/commit/bdcaa347b9fb71ea9893399a35ab85032df4e193))
* bump the python group with 2 updates ([#610](https://github.com/lakana-labs/lakana/issues/610)) ([22b980b](https://github.com/lakana-labs/lakana/commit/22b980bff451e4041d1e065999afc80bf2480842))
* bump the python group with 3 updates ([#536](https://github.com/lakana-labs/lakana/issues/536)) ([5a44ccf](https://github.com/lakana-labs/lakana/commit/5a44ccfe032b34518a266f49a46db9dbbdb5ac60))
* bump the ui-runtime group across 1 directory with 2 updates ([#576](https://github.com/lakana-labs/lakana/issues/576)) ([44588df](https://github.com/lakana-labs/lakana/commit/44588df24416e014f2e8f4daaefc076255e97813))
* bump the ui-runtime group across 1 directory with 3 updates ([#768](https://github.com/lakana-labs/lakana/issues/768)) ([8293fdf](https://github.com/lakana-labs/lakana/commit/8293fdf818e565cd3e433207d259a732cc4a5995))
* bump ty from 0.0.100 to 0.0.101 ([#611](https://github.com/lakana-labs/lakana/issues/611)) ([69cc3fa](https://github.com/lakana-labs/lakana/commit/69cc3fa8717b9aa4e8ff92f3c2f0fbfe4a99034b))
* bump ty from 0.0.101 to 0.0.102 ([#645](https://github.com/lakana-labs/lakana/issues/645)) ([f100812](https://github.com/lakana-labs/lakana/commit/f10081263dea61631ad07dca23458797230e70e8))
* bump ty from 0.0.102 to 0.0.104 ([#690](https://github.com/lakana-labs/lakana/issues/690)) ([201872f](https://github.com/lakana-labs/lakana/commit/201872f353a2fcdb11e74ae61d95610eb30781f4))
* bump ty from 0.0.104 to 0.0.105 ([#776](https://github.com/lakana-labs/lakana/issues/776)) ([701f37a](https://github.com/lakana-labs/lakana/commit/701f37a5d3fe0b91bcd51ff9b6ff6ff40095e99b))
* bump ty from 0.0.105 to 0.0.109 ([#850](https://github.com/lakana-labs/lakana/issues/850)) ([47e0ac2](https://github.com/lakana-labs/lakana/commit/47e0ac2b412f53e5461085501d7057ec97eece59))
* bump ty from 0.0.97 to 0.0.99 ([#530](https://github.com/lakana-labs/lakana/issues/530)) ([42e1b24](https://github.com/lakana-labs/lakana/commit/42e1b24e1e72e56d3bcb9e6c34252489e98ee556))
* bump ty from 0.0.99 to 0.0.100 ([#582](https://github.com/lakana-labs/lakana/issues/582)) ([bac4ffa](https://github.com/lakana-labs/lakana/commit/bac4ffafa4be1c8005836351cc3fa69b86821751))
* bump typer from 0.28.0 to 0.29.0 in the python group across 1 directory ([#581](https://github.com/lakana-labs/lakana/issues/581)) ([e66efd5](https://github.com/lakana-labs/lakana/commit/e66efd52a76b4ab33197a069ca1f3c1a8e5c6b02))
* bump uv from 0.13.7 to 0.13.8 in the python group ([#646](https://github.com/lakana-labs/lakana/issues/646)) ([4ba5487](https://github.com/lakana-labs/lakana/commit/4ba548795d2a86d36d168ef815689d21e4ca2fea))
* **query:** sqlglot 30.31, read DuckDB SQL through Lakana's own parser ([57ea70a](https://github.com/lakana-labs/lakana/commit/57ea70a1ceea3f3462b91be4b38c42b1c99b93f1))

## [0.22.0](https://github.com/lakana-labs/lakana/compare/v0.21.0...v0.22.0) (2026-11-07)


### ⚠ BREAKING CHANGES

* **catalog:** a deploy now reads the repository's root `glossary` path as the business glossary. A root file named `glossary`, a root folder whose name differs only in case (`Glossary/`), or `.yml` files, subfolders, symlinks or YAML files that are not glossary terms under `glossary/`, now refuse the deploy. Rename or remove that content before upgrading.
* **catalog:** every deploy now reads the path translations at the root of the repository, so a repository whose root already has a translations folder or file for something else is refused at deploy; rename it or move it out of the root before you deploy. A project that declares main_language, a label or a translation deploys manifest version 11, which needs workers of this release; upgrade the server and every worker first.
* **core:** a hand-written check whose name the same table's header now generates (`key_unique`, `key_not_null` or `ref_<column>` on a table that declares `key:` or `references:`) is refused at deploy, and so is one whose name ends in ` (generated)`; rename it under `checks/`. Existing `write: merge` assets gain `key_unique` and `key_not_null` checks, which block unless `checks.on_failure` says `warn`; deduplicate the key columns, or set `checks: key: warn` in the asset's header. A merge keyed on a float or double column now fails its key checks; cast the key column to a decimal, integer or text type. Generated checks count toward the 50-check limit of a table, so a table close to it may be refused at deploy; remove or merge hand-written checks. A merge key of more than 8 columns is refused; shorten it to the columns that identify one row. Projects with `write: merge` or any model field write manifest version 9, which needs workers of this release; upgrade the server and the workers together. A blocked or failed referenced table now skips the tables that reference it (`upstream_failed`); fix the referenced table first.

### Features

* **catalog:** act on table health signals: block, off, notifications and freshness ([#456](https://github.com/lakana-labs/lakana/issues/456)) ([428cf89](https://github.com/lakana-labs/lakana/commit/428cf891975da159fa331df7f37cadc448844eb8)), closes [#340](https://github.com/lakana-labs/lakana/issues/340)
* **catalog:** ask the metadata graph what a change breaks and how tables join ([#450](https://github.com/lakana-labs/lakana/issues/450)) ([82d3953](https://github.com/lakana-labs/lakana/commit/82d39538522f1f6245edde3584863bd8b5c90b86)), closes [#374](https://github.com/lakana-labs/lakana/issues/374) [#452](https://github.com/lakana-labs/lakana/issues/452)
* **catalog:** commit a history write in one snapshot ([#429](https://github.com/lakana-labs/lakana/issues/429)) ([c0ce225](https://github.com/lakana-labs/lakana/commit/c0ce225d1bdd4140619c12eb9e5ae87943672406))
* **catalog:** declare a table's measures in the asset header ([#414](https://github.com/lakana-labs/lakana/issues/414)) ([56a6b16](https://github.com/lakana-labs/lakana/commit/56a6b161a7b7b3985342d972e05a703ce3f53c89))
* **catalog:** declare translated labels and descriptions for tables and columns ([c937745](https://github.com/lakana-labs/lakana/commit/c937745c1f00bcc2aad64ba2b3931bfab147c313))
* **catalog:** find tables and columns by their labels in the reader's language ([#423](https://github.com/lakana-labs/lakana/issues/423)) ([ef446f8](https://github.com/lakana-labs/lakana/commit/ef446f876db13a38d742d4413f49e919691d1b4a)), closes [#251](https://github.com/lakana-labs/lakana/issues/251)
* **catalog:** keep a business glossary in the project and check it at deploy ([dabfba0](https://github.com/lakana-labs/lakana/commit/dabfba0a39fcf8bae965fdf8a1c89014849f3d5b))
* **catalog:** name what a removed table or retyped column breaks in other repositories ([#466](https://github.com/lakana-labs/lakana/issues/466)) ([9224b06](https://github.com/lakana-labs/lakana/commit/9224b06576cc2c5d9288c12c059433c5b50b56f3)), closes [#446](https://github.com/lakana-labs/lakana/issues/446) [#451](https://github.com/lakana-labs/lakana/issues/451)
* **catalog:** read the glossary through REST, the SDK, the CLI, table get and search ([#444](https://github.com/lakana-labs/lakana/issues/444)) ([cac6af2](https://github.com/lakana-labs/lakana/commit/cac6af27b89a50fa7212f7a147d90dca711437d8)), closes [#375](https://github.com/lakana-labs/lakana/issues/375)
* **catalog:** record and show table health signals ([#453](https://github.com/lakana-labs/lakana/issues/453)) ([56bc383](https://github.com/lakana-labs/lakana/commit/56bc383044f7d95300e2955cd261c5f08c5adaab))
* **catalog:** show a table's measures in table get, REST, the SDK and search ([#420](https://github.com/lakana-labs/lakana/issues/420)) ([9a81cb0](https://github.com/lakana-labs/lakana/commit/9a81cb00c2f1519d56b31d16e56f360ee73752a5)), closes [#255](https://github.com/lakana-labs/lakana/issues/255)
* **catalog:** show a table's model in table get, search and a references route ([#387](https://github.com/lakana-labs/lakana/issues/387)) ([b160e1f](https://github.com/lakana-labs/lakana/commit/b160e1fa0dd69758d1e6570ff0830af0a6124646)), closes [#250](https://github.com/lakana-labs/lakana/issues/250)
* **catalog:** store, show and edit labels and descriptions per language ([#422](https://github.com/lakana-labs/lakana/issues/422)) ([e0f36a0](https://github.com/lakana-labs/lakana/commit/e0f36a08df2d7c0e4f56a3d746faf34850fafed7))
* **catalog:** walk the model metadata as a graph: lineage and neighbours ([#447](https://github.com/lakana-labs/lakana/issues/447)) ([d87c8aa](https://github.com/lakana-labs/lakana/commit/d87c8aaa4f1f9351de67b1136da01c1c8e4aeccb))
* **cli:** a medallion-and-star template for lakana init, and the star-schema guide ([#478](https://github.com/lakana-labs/lakana/issues/478)) ([0cb9ebd](https://github.com/lakana-labs/lakana/commit/0cb9ebd2f87f3589daceee8676d4180081a3b4c5)), closes [#254](https://github.com/lakana-labs/lakana/issues/254) [#249](https://github.com/lakana-labs/lakana/issues/249)
* **core:** declare a table's kind, grain, key and references in the asset header ([#384](https://github.com/lakana-labs/lakana/issues/384)) ([944cb90](https://github.com/lakana-labs/lakana/commit/944cb905f4fd8851249175f6fc93e29008fdb440))
* **core:** declare layer rules in lakana.yaml and enforce them at deploy ([#425](https://github.com/lakana-labs/lakana/issues/425)) ([821289d](https://github.com/lakana-labs/lakana/commit/821289d9bc5c17efd0830459bf62efd6ae41e3e2)), closes [#252](https://github.com/lakana-labs/lakana/issues/252)
* **core:** generate key and reference checks from the asset header ([ea213ca](https://github.com/lakana-labs/lakana/commit/ea213ca4502a312be5afefbd47bc21b18c1c32b9))
* **core:** write: history for SQL assets, with valid-at references ([#430](https://github.com/lakana-labs/lakana/issues/430)) ([7b6a210](https://github.com/lakana-labs/lakana/commit/7b6a2105a44c17ce47e84f7ed06ec1db05de2004))
* **policy:** apply an access file, guard the scopes it manages, and show its status ([#464](https://github.com/lakana-labs/lakana/issues/464)) ([9277a5b](https://github.com/lakana-labs/lakana/commit/9277a5b87276695db449c7c7c0953b8a36a927ef)), closes [#46](https://github.com/lakana-labs/lakana/issues/46)
* **policy:** bind row filters and column masks to field ids ([#461](https://github.com/lakana-labs/lakana/issues/461)) ([676e849](https://github.com/lakana-labs/lakana/commit/676e849fe08871740a4dce34bf8840284c8f8a99)), closes [#120](https://github.com/lakana-labs/lakana/issues/120)
* **policy:** export access as a file and plan its changes ([#462](https://github.com/lakana-labs/lakana/issues/462)) ([84325cd](https://github.com/lakana-labs/lakana/commit/84325cd12023f72e1c46c59d3405b1a7ebe6e6d3))
* **policy:** warn when a schema change breaks a row filter or column mask ([#402](https://github.com/lakana-labs/lakana/issues/402)) ([eeee12d](https://github.com/lakana-labs/lakana/commit/eeee12d0d63115db254e3c67915f78f5553b7822)), closes [#376](https://github.com/lakana-labs/lakana/issues/376)
* **sdk:** read late files inside a lookback window ([#458](https://github.com/lakana-labs/lakana/issues/458)) ([a44a217](https://github.com/lakana-labs/lakana/commit/a44a2173482d6cddd9e701572e72931fe318a06e)), closes [#344](https://github.com/lakana-labs/lakana/issues/344)
* **sdk:** write="history" for Python assets ([#432](https://github.com/lakana-labs/lakana/issues/432)) ([6d659d5](https://github.com/lakana-labs/lakana/commit/6d659d51394cbb05241a6cdc8609772a641bfbe5)), closes [#253](https://github.com/lakana-labs/lakana/issues/253)
* **worker:** a setting that forbids DuckDB extension downloads, for offline sites ([#490](https://github.com/lakana-labs/lakana/issues/490)) ([84e566d](https://github.com/lakana-labs/lakana/commit/84e566db3cf0a69517686793d437c102a428d4b7))
* **worker:** record peak memory, processor time and bytes read of each attempt ([#474](https://github.com/lakana-labs/lakana/issues/474)) ([5f1b2a5](https://github.com/lakana-labs/lakana/commit/5f1b2a515a3f870982c580c02148501c37a32989)), closes [#282](https://github.com/lakana-labs/lakana/issues/282)


### Bug Fixes

* **catalog:** accept range() in lineage and name why a table function is refused ([#483](https://github.com/lakana-labs/lakana/issues/483)) ([77115a8](https://github.com/lakana-labs/lakana/commit/77115a87600e31c2f5913718020fde8bb8cd4176)), closes [#477](https://github.com/lakana-labs/lakana/issues/477) [#467](https://github.com/lakana-labs/lakana/issues/467) [#476](https://github.com/lakana-labs/lakana/issues/476)
* **catalog:** admin group leave, zero-count loads, mask links after renames, term search language ([#465](https://github.com/lakana-labs/lakana/issues/465)) ([835702d](https://github.com/lakana-labs/lakana/commit/835702d62589caf09d546e10182b8b956fba3242)), closes [#463](https://github.com/lakana-labs/lakana/issues/463) [#457](https://github.com/lakana-labs/lakana/issues/457) [#460](https://github.com/lakana-labs/lakana/issues/460) [#445](https://github.com/lakana-labs/lakana/issues/445)
* **catalog:** M8d batch 1 — per-reader issue cap, history references, fewer folds ([#459](https://github.com/lakana-labs/lakana/issues/459)) ([04350ee](https://github.com/lakana-labs/lakana/commit/04350ee170e5fabd99b257392117f40272342d29)), closes [#442](https://github.com/lakana-labs/lakana/issues/442) [#431](https://github.com/lakana-labs/lakana/issues/431) [#433](https://github.com/lakana-labs/lakana/issues/433) [#434](https://github.com/lakana-labs/lakana/issues/434)
* **core:** fail and announce a run whose check phase never finishes ([#424](https://github.com/lakana-labs/lakana/issues/424)) ([f06cb12](https://github.com/lakana-labs/lakana/commit/f06cb12c673f426cf03430ff6d4d56490d7289d7)), closes [#99](https://github.com/lakana-labs/lakana/issues/99) [#365](https://github.com/lakana-labs/lakana/issues/365)
* honest messages and follow-ups for orphaned locations, schema mismatches and deploy job starts ([#404](https://github.com/lakana-labs/lakana/issues/404)) ([8d37e12](https://github.com/lakana-labs/lakana/commit/8d37e1249191506e8eb37f5e3699737a7948edaf)), closes [#371](https://github.com/lakana-labs/lakana/issues/371) [#377](https://github.com/lakana-labs/lakana/issues/377) [#368](https://github.com/lakana-labs/lakana/issues/368)
* **security:** keep tables a reader may not read out of run views, notes, notifications and logs ([#401](https://github.com/lakana-labs/lakana/issues/401)) ([ff6d8d7](https://github.com/lakana-labs/lakana/commit/ff6d8d76286618873b536c2432294ca89b66bae9)), closes [#385](https://github.com/lakana-labs/lakana/issues/385)


### Performance Improvements

* **policy:** list environments with a constant number of authorization queries ([#489](https://github.com/lakana-labs/lakana/issues/489)) ([4b35c7c](https://github.com/lakana-labs/lakana/commit/4b35c7cc87a3ff518ea85d3abfcfceb9407652fc)), closes [#369](https://github.com/lakana-labs/lakana/issues/369)


### Documentation

* checks stay at block, warn and keep before v1.0.0 ([#382](https://github.com/lakana-labs/lakana/issues/382)) ([b0304b7](https://github.com/lakana-labs/lakana/commit/b0304b7171f4219d6338ffee21ab0fa37930f1c0))
* drop graphify from the agent workflow ([#436](https://github.com/lakana-labs/lakana/issues/436)) ([bc8e3c1](https://github.com/lakana-labs/lakana/commit/bc8e3c171b1aca5cd9a2e1d7a04d8bd7a92f2ba5)), closes [#435](https://github.com/lakana-labs/lakana/issues/435)
* keep tool output small, in CLAUDE.md ([#440](https://github.com/lakana-labs/lakana/issues/440)) ([1f34bda](https://github.com/lakana-labs/lakana/commit/1f34bda5df4bf3cc0febd9632000d09aa196167e)), closes [#439](https://github.com/lakana-labs/lakana/issues/439)
* notes for 0.21.0, graphify in worktrees, and the M8d metadata graph and glossary ([#379](https://github.com/lakana-labs/lakana/issues/379)) ([f4fb004](https://github.com/lakana-labs/lakana/commit/f4fb0041fb21699f44f2fec78935e99f55a29489))
* state the boundaries of the semantic-layer and plugin exclusions ([#381](https://github.com/lakana-labs/lakana/issues/381)) ([0d99306](https://github.com/lakana-labs/lakana/commit/0d993069b3e4f5d3ee69cd9373522bc4611fc43f))
* upgrade notes for 0.22.0 ([#499](https://github.com/lakana-labs/lakana/issues/499)) ([cca7f9c](https://github.com/lakana-labs/lakana/commit/cca7f9c328bca1da69af0569636e2689c00160c1))
* what leaves the machine, exporting the audit log, and installing without internet access ([#494](https://github.com/lakana-labs/lakana/issues/494)) ([36bbfe4](https://github.com/lakana-labs/lakana/commit/36bbfe48ebfe9b99f36685177bfe59af2f437cbd)), closes [#42](https://github.com/lakana-labs/lakana/issues/42)


### Dependencies

* bump alpine in the worker tests' sshd image ([#406](https://github.com/lakana-labs/lakana/issues/406)) ([74ace2f](https://github.com/lakana-labs/lakana/commit/74ace2f8b8b5ef43dc27841a16c23c715f7438d0))
* bump astral-sh/uv from 0.13.5 to 0.13.6 in the images group ([#409](https://github.com/lakana-labs/lakana/issues/409)) ([fa2130d](https://github.com/lakana-labs/lakana/commit/fa2130d91f5178eb2063a5fc6f151a2a378a9141))
* bump astral-sh/uv from 0.13.6 to 0.13.7 in the images group ([#470](https://github.com/lakana-labs/lakana/issues/470)) ([a4b2437](https://github.com/lakana-labs/lakana/commit/a4b2437764478f7da466bac24f6d02950d9a414e))
* bump ruff from 0.17.1 to 0.17.3 ([#413](https://github.com/lakana-labs/lakana/issues/413)) ([25b9c97](https://github.com/lakana-labs/lakana/commit/25b9c9721f425feee051f9943d518db18eb20eeb))
* bump the python group across 1 directory with 4 updates ([#418](https://github.com/lakana-labs/lakana/issues/418)) ([89274aa](https://github.com/lakana-labs/lakana/commit/89274aab8f5fa652df920264fce9cb3a9b7970fc))
* bump the python group across 1 directory with 8 updates ([#496](https://github.com/lakana-labs/lakana/issues/496)) ([c48930c](https://github.com/lakana-labs/lakana/commit/c48930c55aa812df5d8a4adfeaae99cb3b6e9e3f))
* bump ty from 0.0.89 to 0.0.92 ([#412](https://github.com/lakana-labs/lakana/issues/412)) ([194ebba](https://github.com/lakana-labs/lakana/commit/194ebba4001b179194d0874ac3dfaa7c4e6c7ba8))
* bump ty from 0.0.92 to 0.0.97 ([#473](https://github.com/lakana-labs/lakana/issues/473)) ([d36ea10](https://github.com/lakana-labs/lakana/commit/d36ea108f3a87ca80e0c6f36daddfbb294016034))
* hold sqlglot below 30.25 until the query rewrite is adapted ([#419](https://github.com/lakana-labs/lakana/issues/419)) ([85a89c7](https://github.com/lakana-labs/lakana/commit/85a89c769e31d3241fb72bcde1d6c7b7cc349462)), closes [#415](https://github.com/lakana-labs/lakana/issues/415)

## [0.21.0](https://github.com/lakana-labs/lakana/compare/v0.20.0...v0.21.0) (2026-10-28)


### ⚠ BREAKING CHANGES

* **core:** a job's `triggers` (`GET .../jobs`, `GET .../jobs/{job}`, and the pause and resume answers) may now contain `{"kind": "deploy"}`, between `schedule` and `on_demand`, for a job with `on_deploy: true`. A REST client that reads every trigger kind must ignore a kind it does not know, as the Jobs reference asks, or handle `deploy`, which has no other fields. The SDK of every release ignores unknown kinds; this release's SDK reads `deploy`.
* **security:** under the local runner (`lakana local` or `LAKANA_RUN__RUNNER=local`), `lakana connection test` for postgresql, mariadb and sqlite-file connections now needs the database drivers next to the worker; install `lakana[assets]` in the worker's environment. Without them the test fails with a message saying what to install, where it used to report "credentials not checked yet". Under the Docker runner nothing changes: the task image brings the drivers.
* **security:** builds and tasks no longer reach any Docker network's gateway or the Docker host's well-known names (host.docker.internal and similar); a package index or source on the Docker host must be reached by an address that is not refused, or moved off the host. List every address of the Docker host (LAN, VPN, virbr0, 192.168.65.0/24 on Docker Desktop) in LAKANA_LAUNCHER__EGRESS_REFUSED (LAKANA_EGRESS_REFUSED in the Compose bundle's .env). The launcher's run request gains the required fields `egress` and `relay`: upgrade the launcher and the workers together.
* **worker:** a LAKANA_RUN__CA_BUNDLE without a certificate, with a private key, with TRUSTED CERTIFICATE blocks, with a damaged, cut-off or non-plain (e.g. X509 CERTIFICATE) block, or larger than 1 MiB now stops the worker under either runner, and the local runner refuses a cache directory other users can write to; only the file's certificates are used. Local builds and tasks trust Mozilla's roots plus that file; local tasks used the host's system store before, so a company CA installed only in the system store must be added to the file. Fix the file (plain certificates, at most 1 MiB) before upgrading. The launcher's run and build requests gain a required `trust` field, so upgrade the launcher and the workers together.
* **sdk:** a Python asset's function parameter named `ctx` now receives the asset's context and is never an input; an asset that reads a table through a parameter called `ctx` fails to deploy. Rename the parameter and its key in `inputs={...}`, then deploy again.

### Features

* **catalog:** connections per environment, declared by assets and checked at deploy ([#320](https://github.com/lakana-labs/lakana/issues/320)) ([560877b](https://github.com/lakana-labs/lakana/commit/560877b5bd33896345139d033949d3eb3a8f17d9)), closes [#85](https://github.com/lakana-labs/lakana/issues/85) [#321](https://github.com/lakana-labs/lakana/issues/321)
* **cli:** lakana connection test checks that a connection is reachable ([#339](https://github.com/lakana-labs/lakana/issues/339)) ([66e16b7](https://github.com/lakana-labs/lakana/commit/66e16b7856a3512fcd526ab1d9f4eb14e4b79220))
* **cli:** lakana init --template for files, SQL and REST ingestion, with tested recipes ([#354](https://github.com/lakana-labs/lakana/issues/354)) ([facb5ea](https://github.com/lakana-labs/lakana/commit/facb5ead579104805473add0dd345fa149bebbd7)), closes [#56](https://github.com/lakana-labs/lakana/issues/56)
* **cli:** lakana init --template python writes a Python sample with its lock ([#366](https://github.com/lakana-labs/lakana/issues/366)) ([75ce996](https://github.com/lakana-labs/lakana/commit/75ce996246f264de1f3c4329a9b8582f716eab02)), closes [#131](https://github.com/lakana-labs/lakana/issues/131)
* **cli:** lakana load writes a local file into the bronze layer, checked by the server ([#352](https://github.com/lakana-labs/lakana/issues/352)) ([024768a](https://github.com/lakana-labs/lakana/commit/024768a6be8f23364153319abb619507d9c1a1da)), closes [#29](https://github.com/lakana-labs/lakana/issues/29)
* **cli:** the Compose bundle mounts ingestion roots, and its smoke test proves M6 ([#355](https://github.com/lakana-labs/lakana/issues/355)) ([5480f7d](https://github.com/lakana-labs/lakana/commit/5480f7d03cdce1a6c2bec7f06d4fdd6681a9d6cb))
* **core:** start a job after each deploy with on_deploy: true ([9d70148](https://github.com/lakana-labs/lakana/commit/9d7014845791d45cc192655cbafb32a1f5ddc6de))
* **sdk:** fetch connection credentials at run time; write: append and merge ([7abf9b0](https://github.com/lakana-labs/lakana/commit/7abf9b0e524eab3252efcef434b43fb2d741df26))
* **sdk:** let a Python asset's table adopt a new schema with evolve_schema ([#378](https://github.com/lakana-labs/lakana/issues/378)) ([bbd9d2e](https://github.com/lakana-labs/lakana/commit/bbd9d2e24394c5c21eb8b3e96ba298ac3c7c59ac)), closes [#50](https://github.com/lakana-labs/lakana/issues/50)
* **sdk:** OAuth2 for http connections, sent to their own host only and checked by the test ([#348](https://github.com/lakana-labs/lakana/issues/348)) ([acfcc6a](https://github.com/lakana-labs/lakana/commit/acfcc6ab502dcaf2646b59317a7498e6de4db2ec))
* **sdk:** read CSV, Parquet, JSON and spreadsheets from directory connections ([#343](https://github.com/lakana-labs/lakana/issues/343)) ([d4dc136](https://github.com/lakana-labs/lakana/commit/d4dc136f032fc8d469c4ff53e6d176b77230d7f3))
* **sdk:** read files from S3, GCS, Azure and HTTPS connections through the task's proxy ([#345](https://github.com/lakana-labs/lakana/issues/345)) ([be93a01](https://github.com/lakana-labs/lakana/commit/be93a01838252ef69da8e264bff36cf5484cc015)), closes [#26](https://github.com/lakana-labs/lakana/issues/26)
* **sdk:** read PostgreSQL, MariaDB and SQLite connections with sql.read ([#346](https://github.com/lakana-labs/lakana/issues/346)) ([081e6e2](https://github.com/lakana-labs/lakana/commit/081e6e2e1ca4ff0c2f2358caf9d91fb53bca784c))
* **sdk:** read REST APIs with pagination, auth and retries through rest.read ([#349](https://github.com/lakana-labs/lakana/issues/349)) ([d31f762](https://github.com/lakana-labs/lakana/commit/d31f7622bdb546a4d9b2bae92f7c9b56efdc6318)), closes [#28](https://github.com/lakana-labs/lakana/issues/28)
* **security:** check database and GCS credentials in the connection test ([4539251](https://github.com/lakana-labs/lakana/commit/45392513f7915eb0c9f338469f920aed6b95f5ff))
* **security:** connection tests run in a container under a task's own network rules ([#342](https://github.com/lakana-labs/lakana/issues/342)) ([8e2ce8f](https://github.com/lakana-labs/lakana/commit/8e2ce8fd086612c42dc2484e9e4ea81d1c7216ab)), closes [#308](https://github.com/lakana-labs/lakana/issues/308)
* **security:** the launcher gives tasks an egress token and a relay to declared hosts ([34b8767](https://github.com/lakana-labs/lakana/commit/34b8767fac2bffc47703a3614e7177af596f062c))
* **worker:** build and task containers trust a private certificate authority ([b14717f](https://github.com/lakana-labs/lakana/commit/b14717f6f7059c5c4eae24d8a1403410550ae526))
* **worker:** route each task to exactly the connections its asset declares ([#335](https://github.com/lakana-labs/lakana/issues/335)) ([4fd4ccf](https://github.com/lakana-labs/lakana/commit/4fd4ccfd391489411f9e9ed9731e150da9890dab))


### Bug Fixes

* **ci:** give the slow-test ratchet's confirm rerun a margin ([#331](https://github.com/lakana-labs/lakana/issues/331)) ([e5af51e](https://github.com/lakana-labs/lakana/commit/e5af51eba669626111bffbf7bb7b5291541d6974))
* **cli:** refuse non-UTF-8 CSV everywhere, clean stdin secrets, bound Parquet batches ([#362](https://github.com/lakana-labs/lakana/issues/362)) ([57a42fd](https://github.com/lakana-labs/lakana/commit/57a42fd81c573ad844d921092f24cc6c5b9d04b9)), closes [#351](https://github.com/lakana-labs/lakana/issues/351) [#353](https://github.com/lakana-labs/lakana/issues/353) [#358](https://github.com/lakana-labs/lakana/issues/358)
* hardening follow-ups for query results, asset discovery and secrets ([#370](https://github.com/lakana-labs/lakana/issues/370)) ([65b5056](https://github.com/lakana-labs/lakana/commit/65b5056ed4ea75771f4b5eac04ddbfd3abcf411e)), closes [#10](https://github.com/lakana-labs/lakana/issues/10) [#51](https://github.com/lakana-labs/lakana/issues/51) [#65](https://github.com/lakana-labs/lakana/issues/65)
* **query:** keep standard PIVOT, refuse operators by name, safe date filters, stable lineage ([#316](https://github.com/lakana-labs/lakana/issues/316)) ([03e51a9](https://github.com/lakana-labs/lakana/commit/03e51a9b4d4b114f93ca5c1f33b5f0d0e14f4628)), closes [#280](https://github.com/lakana-labs/lakana/issues/280) [#293](https://github.com/lakana-labs/lakana/issues/293) [#178](https://github.com/lakana-labs/lakana/issues/178) [#53](https://github.com/lakana-labs/lakana/issues/53)
* **security:** batch 11 — launcher owner checks, egress caps and ports, stoppable builds ([#315](https://github.com/lakana-labs/lakana/issues/315)) ([4ce8a60](https://github.com/lakana-labs/lakana/commit/4ce8a60c48c5ea95a99f393960e74a295d7a76f2)), closes [#305](https://github.com/lakana-labs/lakana/issues/305) [#302](https://github.com/lakana-labs/lakana/issues/302) [#301](https://github.com/lakana-labs/lakana/issues/301) [#291](https://github.com/lakana-labs/lakana/issues/291)
* **security:** bound compressed bodies, keep libpq out of home, refuse a swapped sqlite file ([#361](https://github.com/lakana-labs/lakana/issues/361)) ([f48033c](https://github.com/lakana-labs/lakana/commit/f48033c4b3fe90e9c248c7c323ba6877b906debe)), closes [#356](https://github.com/lakana-labs/lakana/issues/356) [#357](https://github.com/lakana-labs/lakana/issues/357) [#359](https://github.com/lakana-labs/lakana/issues/359) [#360](https://github.com/lakana-labs/lakana/issues/360)
* **worker:** prove a Python task's write and fail unfixable venv builds for good ([#372](https://github.com/lakana-labs/lakana/issues/372)) ([227ffa3](https://github.com/lakana-labs/lakana/commit/227ffa3b18f84a7fe2416da9ab345403326b5246)), closes [#48](https://github.com/lakana-labs/lakana/issues/48) [#49](https://github.com/lakana-labs/lakana/issues/49)
* **worker:** report a task killed by SIGKILL without Docker's OOMKilled flag as out of memory ([#312](https://github.com/lakana-labs/lakana/issues/312)) ([dddfb95](https://github.com/lakana-labs/lakana/commit/dddfb95dffe858098c426494081a10f3d5dabe71))


### Documentation

* move data modelling and the web interface before the public beta ([#324](https://github.com/lakana-labs/lakana/issues/324)) ([2802cc9](https://github.com/lakana-labs/lakana/commit/2802cc94919d9df6457f102ea8cf2c946ec6224e))
* record what 0.20.0 shipped and the M6 design in the scope and roadmap pages ([#309](https://github.com/lakana-labs/lakana/issues/309)) ([373a669](https://github.com/lakana-labs/lakana/commit/373a669556cbbba122329e884aad0299bf62eef4))


### Dependencies

* bump astral-sh/uv from 0.13.1 to 0.13.5 in the images group across 1 directory ([#296](https://github.com/lakana-labs/lakana/issues/296)) ([227f063](https://github.com/lakana-labs/lakana/commit/227f0631a56d74c5c38b6b69467931e3eb1c3680))
* bump ruff from 0.17.0 to 0.17.1 ([#299](https://github.com/lakana-labs/lakana/issues/299)) ([7bacac0](https://github.com/lakana-labs/lakana/commit/7bacac0045c425f08f14c982a105bd324cdd15ea))
* bump the python group across 1 directory with 2 updates ([#330](https://github.com/lakana-labs/lakana/issues/330)) ([23e789c](https://github.com/lakana-labs/lakana/commit/23e789c3f3f82766248b395d185be7b5e21d0d28))
* bump the python group with 3 updates ([#297](https://github.com/lakana-labs/lakana/issues/297)) ([893093b](https://github.com/lakana-labs/lakana/commit/893093bcb522e64cf8f501b6c297d1bc2673241e))
* bump ty from 0.0.88 to 0.0.89 ([#298](https://github.com/lakana-labs/lakana/issues/298)) ([51cb440](https://github.com/lakana-labs/lakana/commit/51cb440b7962013a974c2b15efa9564f5727403c))

## [0.20.0](https://github.com/lakana-labs/lakana/compare/v0.19.0...v0.20.0) (2026-10-23)


### ⚠ BREAKING CHANGES

* **worker:** a protected environment no longer runs Python tasks on a worker with the local runner (`LAKANA_RUN__RUNNER=local`) or in local mode (`lakana server start --local`): such a task fails before any of its code runs, with `no_runtime` and a message naming the how-to "Run Python tasks in containers". Run those environments' workers with `LAKANA_RUN__RUNNER=docker` (the Compose bundle's default since the previous change), or remove the protection with `lakana env unprotect` where isolation is not needed. SQL assets are not affected.
* **cli:** the Compose bundle runs each Python task in a container of its own and gains the services `launcher` (the only holder of the Docker socket) and `egress` (the environment builds' only way out). An existing bundle needs the new `compose.yaml` and four `.env` lines (`LAKANA_TASK_IMAGE=ghcr.io/lakana-labs/lakana-task:<version>`, `LAKANA_RUNNER=docker`, `LAKANA_DOCKER_SOCKET=/var/run/docker.sock`, `LAKANA_EGRESS_UPSTREAM_PROXY=`) and Docker Engine 28 or later. Task containers sit outside the worker's memory limit (budget `LAKANA_RUN__TASK_MEMORY`, 2 GB, per worker). With the docker runner, builds reach package indexes only through `egress`: `LAKANA_RUN__HTTPS_PROXY` and `LAKANA_RUN__CA_BUNDLE` are refused (put a proxy in `LAKANA_EGRESS_UPSTREAM_PROXY`), and so is an `http://` `LAKANA_RUN__INDEX_URL`; a registered package index on a port other than 443 without a credential, which builds of the local runner reached, is refused (403 from `egress`) until #301 — give it a credential or serve it on port 443. `LAKANA_RUNNER=local` runs tasks as the worker's own processes as before, but the launcher still starts and needs the same `.env` lines and Engine 28; to run without it, remove `launcher`, `egress` and the workers' `launcher` dependency from `compose.yaml` by hand.

### Features

* **cli:** run Python tasks in containers by default in the Compose bundle ([738c329](https://github.com/lakana-labs/lakana/commit/738c3292a0896272e96c232a507a02ce658a4eb9))
* **worker:** run each Python task in its own container with DockerRunner ([#295](https://github.com/lakana-labs/lakana/issues/295)) ([56fa47a](https://github.com/lakana-labs/lakana/commit/56fa47ac57fea968bca002340cbbe9688513c6e7))
* **worker:** run Python tasks of a protected environment only in containers ([c214d2f](https://github.com/lakana-labs/lakana/commit/c214d2f1c88543f8e0e6826be92da1a955f234ec))


### Documentation

* name the 0.20.0 upgrade notes and their row ([#307](https://github.com/lakana-labs/lakana/issues/307)) ([49b0c7d](https://github.com/lakana-labs/lakana/commit/49b0c7da1e076b78bd299c4865480b45b0ea9c7e))
* record what 0.19.0 shipped in the scope and roadmap pages ([#289](https://github.com/lakana-labs/lakana/issues/289)) ([84d652a](https://github.com/lakana-labs/lakana/commit/84d652a66622c2b74ba2a89d0a4d55db4534b44c))

## [0.19.0](https://github.com/lakana-labs/lakana/compare/v0.18.0...v0.19.0) (2026-10-22)


### ⚠ BREAKING CHANGES

* **worker:** the worker runs queries, views, checks and SQL assets on DuckDB 2.0 (duckdb>=2.0,<3) instead of 1.5. Integer division and remainder by zero (`//`, `%`) now fail the query: write `TRY(x // y)` or divide by `NULLIF(y, 0)`. A write of an untyped `NULL AS x` is refused: write `CAST(NULL AS <type>) AS x`. In `FROM generate_series(1, 3) i` the alias `i` is the number, not a struct. `price = 1.1` on a column widened from float to double matches only rows written after the widening (use a range or `round()`). Some Parquet files written by other programs may no longer read. The worker needs macOS 10.15 or newer and, on x86_64 Linux, glibc 2.27 or newer, and a pip-installed worker downloads `httpfs` once more. See "Notes for the next release" in docs/site/explanation/upgrades.md.

### Features

* **query:** let the query process open only the locations of the tables it reads ([#279](https://github.com/lakana-labs/lakana/issues/279)) ([e9a9012](https://github.com/lakana-labs/lakana/commit/e9a9012bfc696965144c50cd0cd63956b33eb2a9))
* **worker:** run queries on DuckDB 2.0 ([baa4f1a](https://github.com/lakana-labs/lakana/commit/baa4f1a3f7725912f164e9de22afa0ad8e290339))


### Bug Fixes

* **query:** hand DuckDB lambdas as LAMBDA x : … and explain untyped NULL and sequence calls ([#284](https://github.com/lakana-labs/lakana/issues/284)) ([0ef3311](https://github.com/lakana-labs/lakana/commit/0ef3311ff7ad7fbbff6db0a4b487749f02c56bbd))
* **security:** refuse a write nested inside a SELECT in the query process ([#286](https://github.com/lakana-labs/lakana/issues/286)) ([818f5dd](https://github.com/lakana-labs/lakana/commit/818f5dd324ce479a799a2e0ec706474c4aaa7650))
* **security:** refuse DuckDB-internal and state-changing functions in queries ([#278](https://github.com/lakana-labs/lakana/issues/278)) ([7c4b911](https://github.com/lakana-labs/lakana/commit/7c4b911b7ccd8952fff702655d7ae250f1e00f29))
* **security:** refuse the extension functions that run SQL on another database in the guard ([#287](https://github.com/lakana-labs/lakana/issues/287)) ([3baf208](https://github.com/lakana-labs/lakana/commit/3baf2086460a52dcd0c0e1f97046fac1581a34fe))
* **worker:** say clearly when the store's certificate cannot be verified, and do not retry ([#283](https://github.com/lakana-labs/lakana/issues/283)) ([4257a93](https://github.com/lakana-labs/lakana/commit/4257a936189a633b64a2f4e5e4068b62f7fb86cd)), closes [#277](https://github.com/lakana-labs/lakana/issues/277)


### Documentation

* name the 0.19.0 upgrade notes and add their row ([#288](https://github.com/lakana-labs/lakana/issues/288)) ([bc8fdf5](https://github.com/lakana-labs/lakana/commit/bc8fdf51109e5fca421bb4a0120645e184d18adf))
* record what 0.18.0 shipped and the data-modelling plan in the scope and roadmap pages ([#273](https://github.com/lakana-labs/lakana/issues/273)) ([62e7ccb](https://github.com/lakana-labs/lakana/commit/62e7ccb09b6d327a5aea068577a3c770aa3e21ee))

## [0.18.0](https://github.com/lakana-labs/lakana/compare/v0.17.0...v0.18.0) (2026-10-21)


### Features

* **sdk:** deploy from GitHub Actions and GitLab CI without a stored secret ([#258](https://github.com/lakana-labs/lakana/issues/258)) ([0552501](https://github.com/lakana-labs/lakana/commit/0552501407f1876bf2d2adf944d72f9b94f61b1a)), closes [#15](https://github.com/lakana-labs/lakana/issues/15)
* **security:** exchange a CI OIDC ID token for a one-deploy Lakana token ([#247](https://github.com/lakana-labs/lakana/issues/247)) ([b890a9c](https://github.com/lakana-labs/lakana/commit/b890a9c94c0958b916e3061c8dcfb95c86972e0a))
* **server:** a readiness check, a worker healthcheck and stable codes for alerts ([#263](https://github.com/lakana-labs/lakana/issues/263)) ([f4deec1](https://github.com/lakana-labs/lakana/commit/f4deec1f47309f9e4374ec886370491c4a902833)), closes [#205](https://github.com/lakana-labs/lakana/issues/205) [#207](https://github.com/lakana-labs/lakana/issues/207)
* **server:** show how much disk an instance uses, and trim the worker's package cache ([#264](https://github.com/lakana-labs/lakana/issues/264)) ([b01c623](https://github.com/lakana-labs/lakana/commit/b01c6238b9be5ccc599059fac7f8aaca5754e5a9)), closes [#206](https://github.com/lakana-labs/lakana/issues/206)


### Bug Fixes

* **catalog:** refuse a storage root in another scheme or without a bucket ([#262](https://github.com/lakana-labs/lakana/issues/262)) ([3f032be](https://github.com/lakana-labs/lakana/commit/3f032be373e54cafb42d4219603cf5607dc27681)), closes [#260](https://github.com/lakana-labs/lakana/issues/260)
* **security:** keep environment roots apart and webhook hosts away from loopback and metadata ([#259](https://github.com/lakana-labs/lakana/issues/259)) ([f98927e](https://github.com/lakana-labs/lakana/commit/f98927ecca8ffb8445e3faf40c0e17bd2b41ba46)), closes [#231](https://github.com/lakana-labs/lakana/issues/231) [#243](https://github.com/lakana-labs/lakana/issues/243)


### Documentation

* a guide and a tutorial for moving SQL transformations to Lakana ([#267](https://github.com/lakana-labs/lakana/issues/267)) ([ceb0172](https://github.com/lakana-labs/lakana/commit/ceb0172b3f1f945623b8730027a4a146a092d7bd)), closes [#61](https://github.com/lakana-labs/lakana/issues/61)
* declare the REST API a versioned contract, and check its schema in CI ([#269](https://github.com/lakana-labs/lakana/issues/269)) ([36b45be](https://github.com/lakana-labs/lakana/commit/36b45be05842f4c28f7b6824ab7550d4ee0d334d)), closes [#7](https://github.com/lakana-labs/lakana/issues/7)
* name the 0.17.0 upgrade notes and add their row ([#245](https://github.com/lakana-labs/lakana/issues/245)) ([5988b33](https://github.com/lakana-labs/lakana/commit/5988b3314d590f6d6a1c3299f8ff38ae65b67550))
* name the 0.18.0 upgrade notes and add their row ([#272](https://github.com/lakana-labs/lakana/issues/272)) ([932cf57](https://github.com/lakana-labs/lakana/commit/932cf57f7667d56d0ddd9a3469e5252b7d1cda11))
* record what 0.17.0 shipped in the scope and roadmap pages ([#248](https://github.com/lakana-labs/lakana/issues/248)) ([7a60dc8](https://github.com/lakana-labs/lakana/commit/7a60dc89f5e0208d82f8894b3c08753973501c69))
* **server:** give every REST route a user-facing summary and description ([#271](https://github.com/lakana-labs/lakana/issues/271)) ([678ecde](https://github.com/lakana-labs/lakana/commit/678ecde2e41e163af82b5dd42f7a571dfe618ba6)), closes [#268](https://github.com/lakana-labs/lakana/issues/268)


### Dependencies

* bump certifi from 2026.7.22 to 2026.10.19 ([#256](https://github.com/lakana-labs/lakana/issues/256)) ([e86d2e4](https://github.com/lakana-labs/lakana/commit/e86d2e496b5df9972b6be564406f77620235e339))

## [0.17.0](https://github.com/lakana-labs/lakana/compare/v0.16.0...v0.17.0) (2026-10-20)


### ⚠ BREAKING CHANGES

* **audit:** holders of the ADMIN role (and of READ_AUDIT_LOG) no longer see query text or column values in other people's audit events: `detail.sql_text` of another principal's QUERY_COMPLETED now reads `{"sha256": ..., "length": ...}`, and `detail.watermark` of their TABLE_WRITE reads `{"hidden": true}`. To see them, grant the new right on the instance: `lakana grant create --kind INSTANCE --principal NAME --action READ_QUERY_TEXT`. Reading other people's events in the audit log is now recorded as ACTIVITY_VIEWED and answers 503 if that record cannot be written. New setting LAKANA_AUDIT__QUERY_TEXT (full, hash or off; default full) on the server and every worker.
* **catalog:** deleting an environment no longer keeps its tables' files for ever. Every managed table becomes a dropped table whose files the worker deletes after LAKANA_TABLES__UNDO_DAYS (7 days by default); until then `lakana env restore ENV` (REST `POST /api/v1/environments/{name}/restore`, SDK `environments.restore`) brings the environment back, and its name cannot be reused. To keep the data, restore within the undo period or raise LAKANA_TABLES__UNDO_DAYS on the server and workers before deleting. `DELETE /api/v1/environments/{name}` now answers 200 with the environment (`deleted_at`, `purge_after`) instead of 204, and `environments.delete` returns it. Environments deleted before the upgrade left no rows and are unaffected.
* **catalog:** a drop of a managed table now deletes its data after an undo period, where before it kept the files for ever: the worker's sweep deletes them once LAKANA_TABLES__UNDO_DAYS (7 by default) have passed, and `--purge` / `purgeRequested=true` make them due at the next sweep instead of deleting the current metadata file in the request. To keep a dropped table's data, restore it with `lakana table undrop` within the period, or set LAKANA_TABLES__UNDO_DAYS higher (up to 365) on the server before dropping. Tables dropped before this release are not deleted.
* **server:** a server started outside the Compose bundle and `lakana server start --local`, without `LAKANA_BOOTSTRAP_PAT_KEY_ID`, that has to create the first administrator now stops at start-up unless `LAKANA_BOOTSTRAP_TOKEN_FILE` is set (or the key id and secret are supplied); the token is written to that file, no longer logged. A supplied key id already used by an earlier token stops the start-up: supply a key id never used before (in a Compose bundle, a new `LAKANA_BOOTSTRAP_PAT_KEY_ID` and `LAKANA_BOOTSTRAP_PAT_SECRET` in `.env`), or unset it and set `LAKANA_BOOTSTRAP_TOKEN_FILE`.

### Features

* **audit:** audit reads of the audit log; others' query text needs READ_QUERY_TEXT ([#88](https://github.com/lakana-labs/lakana/issues/88)) ([644d225](https://github.com/lakana-labs/lakana/commit/644d22556871373951ad5b735f158b6ad7be867e))
* **audit:** record a successful sign-in at most once per credential and window ([#242](https://github.com/lakana-labs/lakana/issues/242)) ([a83a4f1](https://github.com/lakana-labs/lakana/commit/a83a4f17a6f93a250067d6bec020a27bfaa824b9)), closes [#217](https://github.com/lakana-labs/lakana/issues/217)
* **audit:** record when a manager views other people's queries or table readers ([#233](https://github.com/lakana-labs/lakana/issues/233)) ([bb69d7a](https://github.com/lakana-labs/lakana/commit/bb69d7adbffc57ca47856ada3a0736fca2911bb2))
* **catalog:** claim a table's location before writing, and clean up what never landed ([#218](https://github.com/lakana-labs/lakana/issues/218)) ([c90b134](https://github.com/lakana-labs/lakana/commit/c90b134b5d916d04bd165e5c9d21252ac012e5e7)), closes [#90](https://github.com/lakana-labs/lakana/issues/90)
* **catalog:** keep a dropped table's files for an undo period, then delete them; undrop ([27f9d3c](https://github.com/lakana-labs/lakana/commit/27f9d3c38ab7f00dcee3a3233aad05b7d4e8c3a1)), closes [#94](https://github.com/lakana-labs/lakana/issues/94)
* **catalog:** let a table or an environment's tables expire ([#227](https://github.com/lakana-labs/lakana/issues/227)) ([468f2f4](https://github.com/lakana-labs/lakana/commit/468f2f445d58a9564d52b39e0ef376b6e6723faa)), closes [#87](https://github.com/lakana-labs/lakana/issues/87)
* **catalog:** list and remove table directories left without a location record ([#230](https://github.com/lakana-labs/lakana/issues/230)) ([e5d227c](https://github.com/lakana-labs/lakana/commit/e5d227c9ca0f5e60049ac1f5dabefc41943ab62e)), closes [#229](https://github.com/lakana-labs/lakana/issues/229)
* **security:** verify CI OIDC ID tokens and move the egress client to core ([#244](https://github.com/lakana-labs/lakana/issues/244)) ([5867244](https://github.com/lakana-labs/lakana/commit/5867244a2c2aa3bf5f19c9481589b1e4c8a427ff))
* **server:** a deploy that waits says why ([#212](https://github.com/lakana-labs/lakana/issues/212)) ([8937a86](https://github.com/lakana-labs/lakana/commit/8937a864c9e8327960e715721a79745d6fd34371)), closes [#92](https://github.com/lakana-labs/lakana/issues/92)


### Bug Fixes

* **catalog:** delete an environment's table files after the undo period, with restore ([#213](https://github.com/lakana-labs/lakana/issues/213)) ([29db99e](https://github.com/lakana-labs/lakana/commit/29db99ed7e0fb00bf16f616719f8de8a0c7ee621))
* **query:** accept a query that is only a VALUES list ([#204](https://github.com/lakana-labs/lakana/issues/204)) ([db65791](https://github.com/lakana-labs/lakana/commit/db6579163a2f83dcf4410f7b3451dc296c324a50)), closes [#198](https://github.com/lakana-labs/lakana/issues/198)
* **query:** refuse malformed queries the guard could not read, and steady a token test ([#219](https://github.com/lakana-labs/lakana/issues/219)) ([8135727](https://github.com/lakana-labs/lakana/commit/8135727e2f0a28df798f0e94763816d129ae7bb8)), closes [#215](https://github.com/lakana-labs/lakana/issues/215) [#216](https://github.com/lakana-labs/lakana/issues/216) [#214](https://github.com/lakana-labs/lakana/issues/214)
* **server:** write a minted first-administrator token to a private file, not the log ([4c4974e](https://github.com/lakana-labs/lakana/commit/4c4974ea9781035e42d1389e02ed69de11927ad5)), closes [#208](https://github.com/lakana-labs/lakana/issues/208)


### Documentation

* a guide for running Lakana for other people ([#202](https://github.com/lakana-labs/lakana/issues/202)) ([dc43eec](https://github.com/lakana-labs/lakana/commit/dc43eecd726278bf700969dc27859ed8e3a03a34)), closes [#57](https://github.com/lakana-labs/lakana/issues/57)
* a tested restore, and a second environment with the bundle's storage secret ([#210](https://github.com/lakana-labs/lakana/issues/210)) ([4a24794](https://github.com/lakana-labs/lakana/commit/4a24794e8d2c7fd066b297a0f82ad0579e409858)), closes [#200](https://github.com/lakana-labs/lakana/issues/200) [#201](https://github.com/lakana-labs/lakana/issues/201)
* generate the CLI and settings references, sort the pages by kind, add a security overview ([#197](https://github.com/lakana-labs/lakana/issues/197)) ([048aa78](https://github.com/lakana-labs/lakana/commit/048aa78d0d57fb84482455cff9e0c82191e98e66))
* how to tell whether an instance is healthy ([#209](https://github.com/lakana-labs/lakana/issues/209)) ([38e8360](https://github.com/lakana-labs/lakana/commit/38e83606361c06cb8953abee45ddb25ed6247f56)), closes [#45](https://github.com/lakana-labs/lakana/issues/45)
* test or explain every docs block, link the docs site from shipped files, drop milestone names ([#199](https://github.com/lakana-labs/lakana/issues/199)) ([18d8681](https://github.com/lakana-labs/lakana/commit/18d86816463c543e39b76cd3261de2027f5e88d0)), closes [#55](https://github.com/lakana-labs/lakana/issues/55)
* the upgrade notes name 0.16.0 and explain the paged grants listing ([#195](https://github.com/lakana-labs/lakana/issues/195)) ([496e210](https://github.com/lakana-labs/lakana/commit/496e210abda30f175fc58d68becc70013ab6f501))
* where Lakana fits, and why Apache Iceberg ([#203](https://github.com/lakana-labs/lakana/issues/203)) ([c86302e](https://github.com/lakana-labs/lakana/commit/c86302ea4ed1c9e92af37eacbaee83bad4f9d339)), closes [#64](https://github.com/lakana-labs/lakana/issues/64)


### Dependencies

* bump aiohttp from 3.14.3 to 3.14.5 ([#222](https://github.com/lakana-labs/lakana/issues/222)) ([792c31b](https://github.com/lakana-labs/lakana/commit/792c31be941265945e054cf265484982bf3bf40c))

## [0.16.0](https://github.com/lakana-labs/lakana/compare/v0.15.0...v0.16.0) (2026-10-19)


### ⚠ BREAKING CHANGES

* **server:** `GET /api/v1/grants` without a filter now returns every grant, paged (100 per page; follow `X-Next-Cursor`), where it returned only the instance grants. To list the instance grants, filter the result to grants without an environment. The principal and group lists now come newest first, 100 per page, and are paged the same way; pass `limit` and follow `X-Next-Cursor` to read them all.

### Features

* **catalog:** describe tables and columns ([#183](https://github.com/lakana-labs/lakana/issues/183)) ([daeb547](https://github.com/lakana-labs/lakana/commit/daeb547dd4a91827cd971df53fd2c4eee14707ba)), closes [#140](https://github.com/lakana-labs/lakana/issues/140)
* **catalog:** show a table's health ([#184](https://github.com/lakana-labs/lakana/issues/184)) ([d0cd6eb](https://github.com/lakana-labs/lakana/commit/d0cd6eb50961b105acb08b8198351844a68f1586)), closes [#141](https://github.com/lakana-labs/lakana/issues/141)
* **core:** stable failure codes with a next step for tasks ([#188](https://github.com/lakana-labs/lakana/issues/188)) ([9f7068c](https://github.com/lakana-labs/lakana/commit/9f7068cc4cc31d5a0028c2e95d558c51914322a4)), closes [#145](https://github.com/lakana-labs/lakana/issues/145)
* **server:** filter and page the runs, queries and deploys lists ([#186](https://github.com/lakana-labs/lakana/issues/186)) ([c29a457](https://github.com/lakana-labs/lakana/commit/c29a4572e9062deb5ede196bb36aefe7c1e6c530)), closes [#143](https://github.com/lakana-labs/lakana/issues/143)
* **server:** list grants, explain permissions, search principals and groups ([#191](https://github.com/lakana-labs/lakana/issues/191)) ([225df7c](https://github.com/lakana-labs/lakana/commit/225df7cb6405f601995265ab5b28fc6092de8615)), closes [#147](https://github.com/lakana-labs/lakana/issues/147)
* **server:** read a task's log from an offset ([#187](https://github.com/lakana-labs/lakana/issues/187)) ([f117cd6](https://github.com/lakana-labs/lakana/commit/f117cd67e4e693d5f0175f9f13f39ffa91ed44cd)), closes [#144](https://github.com/lakana-labs/lakana/issues/144)
* **server:** search tables, columns, runs and people ([#185](https://github.com/lakana-labs/lakana/issues/185)) ([217df80](https://github.com/lakana-labs/lakana/commit/217df80f662aaea8b51ace8a2ac570130199d400)), closes [#139](https://github.com/lakana-labs/lakana/issues/139)
* **server:** show a job's triggers ([#190](https://github.com/lakana-labs/lakana/issues/190)) ([3c222b2](https://github.com/lakana-labs/lakana/commit/3c222b2a4140070bd921cec85d73830b66dc9b94)), closes [#146](https://github.com/lakana-labs/lakana/issues/146)


### Bug Fixes

* keep file names in long paths, bound commit-check reads, name a lock wait, faster CLI tests ([#193](https://github.com/lakana-labs/lakana/issues/193)) ([f99dd50](https://github.com/lakana-labs/lakana/commit/f99dd50b4c475cc8dd89cf9fee1106f50d463df8)), closes [#165](https://github.com/lakana-labs/lakana/issues/165) [#171](https://github.com/lakana-labs/lakana/issues/171) [#95](https://github.com/lakana-labs/lakana/issues/95) [#101](https://github.com/lakana-labs/lakana/issues/101)
* **policy:** check a row filter's or column mask's types at creation, and keep a mask's column type ([#177](https://github.com/lakana-labs/lakana/issues/177)) ([42710ba](https://github.com/lakana-labs/lakana/commit/42710ba76403fadce4a5dbedfa516612ba15c5fa)), closes [#126](https://github.com/lakana-labs/lakana/issues/126)
* **worker:** create the attempts directory at start, not in the image ([#181](https://github.com/lakana-labs/lakana/issues/181)) ([ba6c97a](https://github.com/lakana-labs/lakana/commit/ba6c97a619104ad3d1be503ddc4bd09b1a556874)), closes [#173](https://github.com/lakana-labs/lakana/issues/173)

## [0.15.0](https://github.com/lakana-labs/lakana/compare/v0.14.0...v0.15.0) (2026-10-18)


### ⚠ BREAKING CHANGES

* **security:** while an environment has a storage secret, changing its storage options (`lakana env set-storage --option`) needs MANAGE_SECRET in that environment as well as MANAGE_ENVIRONMENT; before, MANAGE_ENVIRONMENT was enough and the secret could be sent to another endpoint. Someone without MANAGE_SECRET is now refused (403, audited); an administrator makes the change. Migration 0035 adds a CHECK constraint on a secret's use and stops if an existing row is inconsistent, naming it.

### Bug Fixes

* clean up task directories on macOS, gate releases on one approval, and check for copied code ([#167](https://github.com/lakana-labs/lakana/issues/167)) ([b214b9f](https://github.com/lakana-labs/lakana/commit/b214b9fbefdfb8d2d7f6065b9c17a4329db6f580)), closes [#164](https://github.com/lakana-labs/lakana/issues/164) [#155](https://github.com/lakana-labs/lakana/issues/155) [#153](https://github.com/lakana-labs/lakana/issues/153) [#157](https://github.com/lakana-labs/lakana/issues/157)
* **security:** storage options need the right to manage secrets; a memory stop records each task ([1378456](https://github.com/lakana-labs/lakana/commit/13784569215cad10427f6550bdbe38ce4077582c))


### Documentation

* the upgrade notes name 0.15.0 ([#174](https://github.com/lakana-labs/lakana/issues/174)) ([ad32fab](https://github.com/lakana-labs/lakana/commit/ad32fab37207712eaf24fad0eca2d8152bdffd43))


### Dependencies

* bump hypothesis from 6.169.3 to 6.169.4 in the python group ([#169](https://github.com/lakana-labs/lakana/issues/169)) ([e069235](https://github.com/lakana-labs/lakana/commit/e069235d907901e26a142886fefa13e97b9b9597))
* bump ty from 0.0.87 to 0.0.88 ([#170](https://github.com/lakana-labs/lakana/issues/170)) ([2374e9b](https://github.com/lakana-labs/lakana/commit/2374e9b97403bd1f2f701e550108f9c9938b8e28))

## [0.14.0](https://github.com/lakana-labs/lakana/compare/v0.13.0...v0.14.0) (2026-10-18)


### ⚠ BREAKING CHANGES

* new images are published as ghcr.io/lakana-labs/lakana instead of ghcr.io/chrschy/lakana. A Compose bundle written by an earlier `lakana bundle init` names the old image in its .env; change LAKANA_IMAGE to ghcr.io/lakana-labs/lakana:<new version> before you pull. Old links to github.com/chrschy/lakana redirect.
* **secrets:** A secret now has one use (a package index, a repository, or its own environment) and Lakana sends it nowhere else. Migration 0034 binds a secret only when exactly one index or repository names it and its environment does not use it for storage or a webhook; every other secret stays unbound, keeps serving its environment's storage and webhooks, and is refused to every index and repository until it is bound. A secret created without a use is unbound as well. Only someone who may manage secrets (ADMIN) binds: holders of MANAGE_PACKAGE_INDEX or MANAGE_REPOSITORY alone can name only a secret already bound to that entry, and changing the URL of an entry with a bound secret needs MANAGE_SECRET in that secret's environment. After upgrading, an administrator runs `lakana secret list --env ENV` in each environment, checks the URLs in `lakana index list` and `lakana repo list`, and binds every credential that shows no use: `lakana secret bind NAME --env ENV --index INDEX` (or `--repository REPO`), and storage and webhook secrets with `--own-env`. A secret serves one entry: where several indexes or repositories shared one, create one secret per entry (`lakana secret create NEW --env ENV --repository REPO --values-stdin`) and point the entry at it (`lakana repo update REPO --credential-secret NEW`). Scripts that create a secret for an index or repository add `--index NAME` or `--repository NAME` to `lakana secret create`.

### Features

* clearer access commands, lakana server stop, a dependency canary, and docs on Pages ([7b6fe89](https://github.com/lakana-labs/lakana/commit/7b6fe892f61fd42a18c0b226c514ee3ca8bd440e))
* **cli:** a sample project in lakana init, and lakana server reset --local ([#133](https://github.com/lakana-labs/lakana/issues/133)) ([6d21c7f](https://github.com/lakana-labs/lakana/commit/6d21c7f547abd7bb5c0366c2dfb7cbb1da77e717))
* **secrets:** bind each secret to one use, and refuse it for any other ([bb3f477](https://github.com/lakana-labs/lakana/commit/bb3f4774790640f2f0fcf196c6fd161eb709acfb))
* **worker:** add the task launcher, the only holder of the Docker socket ([#151](https://github.com/lakana-labs/lakana/issues/151)) ([ee55bc9](https://github.com/lakana-labs/lakana/commit/ee55bc9edf5a0e253ae0628f49dfcf8a11ea653e))


### Bug Fixes

* **security:** keep SeaweedFS's internal APIs off the network the worker uses ([#132](https://github.com/lakana-labs/lakana/issues/132)) ([715647e](https://github.com/lakana-labs/lakana/commit/715647e86d14b2e101772cf90068dd89514fb303))
* **worker:** replace a connection the server reset, and give maintenance a time limit ([#137](https://github.com/lakana-labs/lakana/issues/137)) ([497f41c](https://github.com/lakana-labs/lakana/commit/497f41ceb57928a8fb7d60fbc9a08afa77eea266))
* **worker:** treat a process group of exited processes as gone on macOS ([#152](https://github.com/lakana-labs/lakana/issues/152)) ([a710add](https://github.com/lakana-labs/lakana/commit/a710add782e60e3b088bd07cf01874091b22dc90))


### Documentation

* the upgrade notes name 0.13.0 and 0.12.1 ([#124](https://github.com/lakana-labs/lakana/issues/124)) ([9e7ad74](https://github.com/lakana-labs/lakana/commit/9e7ad74e2d5a980cfe53ef8cb578046d5da62343))
* the upgrade notes name 0.14.0 ([#163](https://github.com/lakana-labs/lakana/issues/163)) ([561716b](https://github.com/lakana-labs/lakana/commit/561716b853ba6c95d17bfc6bb7a129c62d9f0ce9))


### Dependencies

* bump alpine from 3.22 to 3.24 in /packages/lakana-worker/tests/sshd in the test-images group ([#158](https://github.com/lakana-labs/lakana/issues/158)) ([642303f](https://github.com/lakana-labs/lakana/commit/642303f3959162e2435a15dad08c1d59b2bb225d))
* bump the python group with 2 updates ([#159](https://github.com/lakana-labs/lakana/issues/159)) ([6d09852](https://github.com/lakana-labs/lakana/commit/6d09852de0a595b5ab7ec4b593b31b61216a66f3))
* bump ty from 0.0.86 to 0.0.87 ([#160](https://github.com/lakana-labs/lakana/issues/160)) ([f926e83](https://github.com/lakana-labs/lakana/commit/f926e837412d46fbb3cb5a63b464f0c4b61e1977))

## [0.13.0](https://github.com/chrschy/lakana/compare/v0.12.1...v0.13.0) (2026-10-17)


### ⚠ BREAKING CHANGES

* **query:** Iceberg tables are read by field id. A renamed column keeps its data; a column dropped and added again, also by a type change with evolve_schema, is a new column whose older rows read as NULL. Reads of a table whose nested fields were renamed or re-added, that has a column type Lakana cannot read, or whose column names differ only in letter case are refused until the table is fixed. A commit through the Iceberg REST catalog that adds a data file without Iceberg field ids (for example pyiceberg's add_files) is refused (422), as is one of more than 2,000 data files or one whose check takes over 60 seconds; files committed earlier without field ids read as NULL, so write them again. A read under a row filter or column mask is refused when a column the policy uses was renamed or replaced since the policy was created; policies from earlier releases are judged against every schema the table has had. To repair, create each affected policy again for the column it is meant for, then revoke the old one; reads stay refused until the old one is revoked. Migration 0033 adds schema_id to row filters and column masks.

### Bug Fixes

* **policy:** replace the query engine's error text on reads under a row filter or column mask ([#122](https://github.com/chrschy/lakana/issues/122)) ([2a85e81](https://github.com/chrschy/lakana/commit/2a85e81330add357159ade5a20ad98f06a3dc4f0))
* **query:** read Iceberg tables by field id and refuse commits of files without field ids ([0fa4c38](https://github.com/chrschy/lakana/commit/0fa4c385c41fe867d2002ffee60b13f11fdf7af5))
* **query:** refuse a statement that changes data anywhere in a query ([#115](https://github.com/chrschy/lakana/issues/115)) ([47d946b](https://github.com/chrschy/lakana/commit/47d946bd83041d91e055c1bbbdcacd7bfeb323de))

## [0.12.1](https://github.com/chrschy/lakana/compare/v0.12.0...v0.12.1) (2026-10-16)


### Bug Fixes

* **query:** table-qualified columns work; policies on struct and promoted float columns ([#112](https://github.com/chrschy/lakana/issues/112)) ([938ac8c](https://github.com/chrschy/lakana/commit/938ac8c73660efe4e6eb937d56cbc5fcbbe30e82))


### Documentation

* the 0.12.0 upgrade row names all its migrations ([#113](https://github.com/chrschy/lakana/issues/113)) ([0cec6c5](https://github.com/chrschy/lakana/commit/0cec6c5c5e453a3732074b7def0e9a5c37b35a4e))


### Dependencies

* Bump mako from 1.4.1 to 1.4.2 ([#109](https://github.com/chrschy/lakana/issues/109)) ([026ee80](https://github.com/chrschy/lakana/commit/026ee806a28733db718d73289ae2711e75c4a35a))

## 0.12.0 (2026-10-16)


### Features

* first public release of Lakana ([b128830](https://github.com/chrschy/lakana/commit/b12883082763e9503d296ccf09aa8158cf6f7d0a))

## 0.11.0 and earlier

Earlier versions were developed before this repository was public and were not published to
PyPI. The changes from the first public release, 0.12.0, on are listed above.
