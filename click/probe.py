"""Click の公開 API で引数割り当てを観察する。"""
from click import Argument, Command, echo
from click.testing import CliRunner


def show(cities, day, unit):
    echo((cities, day, unit))


for order in ("CUD", "CDU"):
    params = {
        "C": Argument(["cities"], nargs=-1, required=True, envvar="CITIES"),
        "U": Argument(["unit"], default="K"),
        "D": Argument(["day"]),
    }
    command = Command("weather", params=[params[k] for k in order], callback=show)
    for value in (None, "rome"):
        result = CliRunner().invoke(command, ["paris", "monday"], env={"CITIES": value})
        print(order, value, result.exit_code, result.output.strip())
