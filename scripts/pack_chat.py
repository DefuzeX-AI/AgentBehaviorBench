"""Stage a prepared chat environment for upload to a Hugging Face dataset."""
import argparse
from pathlib import Path

from pack_issue import file_sha256, place_image, write_zip
from agentbench.experiment_setup.chat import read_chat_package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent", help="Directory name under experiments/chat/")
    parser.add_argument("--experiments", type=Path, default=Path("experiments"))
    parser.add_argument("--output", type=Path, default=Path("experiments/chat-hub"))
    args = parser.parse_args()
    if not args.agent or not args.agent.isascii() or not args.agent.replace("-", "").replace("_", "").isalnum():
        parser.error("Expected an Agent ID containing letters, digits, '-' or '_'")
    package = args.experiments / "chat" / args.agent
    _, bundle = read_chat_package(package.resolve(), args.agent)
    place_image(bundle, args.experiments, args.output)
    target = args.output / "chat" / (args.agent + ".zip")
    write_zip(package, target)
    print(f"{target}: sha256 = \"{file_sha256(target)}\"")


if __name__ == "__main__":
    main()
