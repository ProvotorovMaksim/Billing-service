"""Reproduce the audited revision without importing its side-effectful modules."""

import subprocess, ast


def old(path):
    return subprocess.check_output(["git", "show", "1bcca36:" + path], text=True)


assert "amount=payment_data.amount" in old("payments.py")
assert "payment.succeded" in old("payments.py")
assert "get(Payment, yookassa_payment_id)" in old("db_provider.py")
assert "Depends" not in old("main.py")
try:
    node = ast.parse(old("kafka_producer.py")).body[-1].body[0].value.args[0]
    from types import SimpleNamespace

    eval(
        compile(ast.Expression(node), "old", "eval"),
        {
            "__builtins__": {},
            "payment": SimpleNamespace(
                user_id=1, subscription_id=1, yookassa_payment_id="a"
            ),
        },
    )
except (ValueError, SyntaxError):
    pass
else:
    raise AssertionError
print("5 baseline regressions reproduced")
