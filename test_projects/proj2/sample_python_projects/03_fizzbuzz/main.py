for n in range(1, 16):
    if n % 15 == 0:
        value = 'FizzBuzz'
    elif n % 3 == 0:
        value = 'Fizz'
    elif n % 5 == 0:
        value = 'Buzz'
    else:
        value = str(n)
    print(value, end=' ')
print()
