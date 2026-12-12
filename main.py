from orchestrator import HotelOrchestrator, setup_logging


def main():
    setup_logging()
    orchestrator = HotelOrchestrator()
    orchestrator.run()


if __name__ == "__main__":
    main()