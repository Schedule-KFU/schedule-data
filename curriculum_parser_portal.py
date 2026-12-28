"""Study plans for the other KFU institutes on the common E-KSU portal."""
import sys

from base_curriculum_parser import run_curriculum_crawler

FACULTIES = {
    "imm": (8172, "Институт математики и механики им. Н.И. Лобачевского"),
    "chemistry": (7, "Химический институт им. А.М. Бутлерова"),
    "geology": (3, "Институт геологии и нефтегазовых технологий"),
    "ecology": (11731, "Институт экологии, биотехнологии и природопользования"),
    "iuef": (9472, "Институт управления, экономики и финансов"),
    "imo": (12124, "Институт международных отношений"),
    "ifmk": (6984, "Институт филологии и межкультурной коммуникации"),
    "ipo": (8010, "Институт психологии и образования"),
    "isfn": (9414, "Институт социально-философских наук и массовых коммуникаций"),
    "journalism": (9418, "Высшая школа журналистики и медиакоммуникаций"),
    "design": (10905, "Институт дизайна и пространственных искусств"),
    "ai": (11479, "Институт искусственного интеллекта, робототехники и системной инженерии"),
}


def main(slugs):
    failed = []
    for slug in slugs or FACULTIES:
        faculty_id, name = FACULTIES[slug]
        try:
            run_curriculum_crawler(faculty_id, name, f"curriculum_{slug}.json")
        except Exception as exc:
            print(f"Failed to refresh {slug}: {exc}", file=sys.stderr)
            failed.append(slug)
    if failed:
        raise SystemExit(f"Failed faculties: {', '.join(failed)}")


if __name__ == "__main__":
    main(sys.argv[1:])
