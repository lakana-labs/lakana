SELECT range AS id, CAST(range % 97 AS DOUBLE) AS amount FROM range(1000)
