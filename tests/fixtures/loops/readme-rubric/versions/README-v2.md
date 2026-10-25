# greet

Prints a greeting on the terminal.

* `--name NAME` sets who is greeted (default: `world`).
* `--times N` prints the greeting N times (default: 1).
* `--shout` prints it in capitals.

```sh
python greet.py --name Ann
# -> Hello, Ann!
```

```sh
python greet.py --name Bo --times 2 --shout
# -> HELLO, BO!
# -> HELLO, BO!
```
