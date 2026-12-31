"""What the instance used per day, by environment, repository, asset and table.

`recording` writes what the workers measured, `upkeep` folds and removes it and records storage,
`reading` answers an administrator. Nothing here knows who asked for the work: a record never
holds an account, a token, an e-mail address or a query's id.
"""
