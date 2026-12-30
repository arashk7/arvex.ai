text = 'python makes small projects fun python'
words = text.lower().split()
counts = {word: words.count(word) for word in sorted(set(words))}
print(counts)
