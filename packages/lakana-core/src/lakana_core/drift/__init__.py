"""Drift: column profiles, the measure that compares two of them, and the alert texts.

Pure: nothing here reads storage or the database. The worker computes a profile from the data
(`lakana_worker.profiles`); the catalog stores it and judges each column against a reference
profile with `measures.judge_column`.
"""
