import csv
from io import StringIO

data = StringIO('name,score\nAlice,91\nBob,84\nCara,95\n')
rows = list(csv.DictReader(data))
average = sum(int(row['score']) for row in rows) / len(rows)
print(f'Students: {len(rows)}')
print(f'Average score: {average:.2f}')
print(f'Top student: {max(rows, key=lambda row: int(row["score"]))["name"]}')
