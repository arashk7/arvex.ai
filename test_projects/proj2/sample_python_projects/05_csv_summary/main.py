import csv
from io import StringIO

data = StringIO('name,score\nAda,95\nLinus,88\nGuido,99\n')
rows = list(csv.DictReader(data))
scores = [int(row['score']) for row in rows]
print(f' students: {len(rows)}')
print(f'average score: {sum(scores) / len(scores):.2f}')
