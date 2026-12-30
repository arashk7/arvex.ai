def fizzbuzz(value: int) -> str:
    if value % 15 == 0:
        return "FizzBuzz"
    if value % 3 == 0:
        return "Fizz"
    if value % 5 == 0:
        return "Buzz"
    return str(value)


if __name__ == "__main__":
    for number in range(1, 16):
        print(fizzbuzz(number))
