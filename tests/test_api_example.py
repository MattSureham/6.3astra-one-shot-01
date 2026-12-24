from scripts.api_example import example
from scripts.live import Service


def test_api_walkthrough_exercises_a_real_database(tmp_path):
    with Service(tmp_path, "http://127.0.0.1:1") as service:
        result = example(service.client)
        current, previous = result["versions"]
        assert result["after"] != result["before"]
        assert current["state"] == "active" and previous["state"] == "superseded"
        assert current["sources"][0]["item_id"] == previous["id"]
        assert current["sources"][0]["note"] == "试运行已结束，改用正式批次。"
