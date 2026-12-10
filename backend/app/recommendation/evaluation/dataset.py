"""A small, manually labelled, ILLUSTRATIVE evaluation dataset.

This is NOT real user data and NOT real news: every article was written for this
evaluation (no publisher, URL or person is real), and the five users are
invented personas. It exists to exercise the comparison of master spec 11.11
end to end, not to estimate how well FeedMind serves real readers.

- 50 articles in 6 of the master specification's 8 categories (section 2.2,
  with its ids and names), published between 1 and 28 days before
  ``EVALUATION_NOW``. One article has no description (spec 11.4).
- 5 users. Each has a written description of their interests, optional
  selected categories, and an interaction history (likes, dislikes and opens
  of history articles) that the approaches may learn from.
- Relevance labels are binary and were assigned by hand from each persona's
  interest description and the article text, before any approach was run.
  User feedback is not used as ground truth (spec 11.11): the labelled articles
  are all outside the user's own history.

Every user follows every source, so a user's candidates are the whole catalog
minus the articles in their own history.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from app.models.enums import FeedbackType
from app.recommendation.profile import ArticleOpen

LIKE, DISLIKE = FeedbackType.LIKE, FeedbackType.DISLIKE

EVALUATION_NOW: Final = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

# The seeded categories of the master specification (section 2.2) used here.
TECHNOLOGY, AI, SCIENCE, BUSINESS, GENERAL_NEWS, SPORTS = 1, 3, 5, 6, 7, 8
CATEGORIES: Final[Mapping[int, str]] = {
    TECHNOLOGY: "Technology",
    AI: "Artificial Intelligence",
    SCIENCE: "Science",
    BUSINESS: "Business",
    GENERAL_NEWS: "General News",
    SPORTS: "Sports",
}


@dataclass(frozen=True, slots=True)
class EvaluationArticle:
    id: int
    title: str
    description: str | None
    category_ids: frozenset[int]
    published_at: datetime | None


@dataclass(frozen=True, slots=True)
class EvaluationUser:
    name: str
    interests: str  # what the labeller assumed when assigning relevance
    preferred_category_ids: frozenset[int]
    feedback: Mapping[int, FeedbackType]
    opens: tuple[ArticleOpen, ...]
    relevant_article_ids: frozenset[int]

    @property
    def history_article_ids(self) -> frozenset[int]:
        """Articles the user interacted with: never candidates, never labelled."""
        return frozenset(self.feedback) | {item.article_id for item in self.opens}


@dataclass(frozen=True, slots=True)
class EvaluationDataset:
    now: datetime
    categories: Mapping[int, str]
    articles: tuple[EvaluationArticle, ...]
    users: tuple[EvaluationUser, ...]

    def article_categories(self) -> dict[int, frozenset[int]]:
        return {article.id: article.category_ids for article in self.articles}

    def candidate_articles(self, user: EvaluationUser) -> list[EvaluationArticle]:
        """The catalog minus the user's own history, in id order."""
        history = user.history_article_ids
        return [article for article in self.articles if article.id not in history]

    def validate(self) -> None:
        """Raise ``ValueError`` if the dataset is inconsistent."""
        ids = [article.id for article in self.articles]
        if len(set(ids)) != len(ids):
            raise ValueError("article ids must be unique")
        known = set(ids)
        for article in self.articles:
            if not article.category_ids <= set(self.categories):
                raise ValueError(f"article {article.id} has an unknown category")
        names = [user.name for user in self.users]
        if len(set(names)) != len(names):
            raise ValueError("user names must be unique")
        for user in self.users:
            if not user.preferred_category_ids <= set(self.categories):
                raise ValueError(f"{user.name} prefers an unknown category")
            if not user.history_article_ids <= known:
                raise ValueError(f"{user.name}'s history has an unknown article")
            if not user.relevant_article_ids:
                raise ValueError(f"{user.name} has no relevant article")
            if not user.relevant_article_ids <= known:
                raise ValueError(f"{user.name} has an unknown relevant article")
            if user.relevant_article_ids & user.history_article_ids:
                raise ValueError(f"{user.name} has a relevant article in history")


def _article(
    article_id: int,
    days_ago: int,
    categories: set[int],
    title: str,
    description: str | None,
) -> EvaluationArticle:
    return EvaluationArticle(
        id=article_id,
        title=title,
        description=description,
        category_ids=frozenset(categories),
        published_at=EVALUATION_NOW - timedelta(days=days_ago),
    )


def _opens(*pairs: tuple[int, int]) -> tuple[ArticleOpen, ...]:
    """``(article_id, days_ago)`` pairs as opens."""
    return tuple(
        ArticleOpen(article_id=article_id, opened_at=EVALUATION_NOW - timedelta(days=d))
        for article_id, d in pairs
    )


# fmt: off
ARTICLES: Final = (
    # --- Candidates for every user (1 to 36) ---------------------------------------
    _article(1, 2, {TECHNOLOGY, AI},
             "Open-source language model rivals larger systems on reasoning tests",
             "The team released the weights of a compact language model and reported"
             " reasoning benchmark results close to models ten times its size."),
    _article(2, 5, {AI},
             "Cheaper fine-tuning lets small teams adapt neural networks",
             "A low-rank adaptation technique fine-tunes large neural networks on a"
             " single graphics card while keeping accuracy close to full training."),
    _article(3, 9, {TECHNOLOGY, AI},
             "Chipmaker launches an accelerator for machine learning inference",
             "The new chip targets data centres that serve machine learning models"
             " and promises lower energy use per prediction."),
    _article(4, 12, {AI, SCIENCE},
             "Deep learning model predicts the structure of rare enzymes",
             "Trained on public protein data, the model predicted enzyme structures"
             " that laboratory methods had struggled to resolve."),
    _article(5, 20, {AI},
             "Regulators publish draft rules for high-risk artificial intelligence",
             "The draft would require audits, documentation and human oversight when"
             " artificial intelligence is used in hiring, lending and healthcare."),
    _article(6, 1, {TECHNOLOGY},
             "Phone makers agree on a common charging port",
             "New phones will ship with the same charging connector, ending years of"
             " incompatible cables."),
    _article(7, 3, {TECHNOLOGY},
             "Browser update speeds up page loading and adds privacy controls",
             "The release turns on a newer network protocol by default and adds"
             " settings that block cross-site tracking."),
    _article(8, 15, {TECHNOLOGY, BUSINESS},
             "Cloud provider reports record revenue from data centre services",
             "Quarterly sales rose sharply as businesses rented more computing"
             " capacity, and the company raised its forecast for the year."),
    _article(9, 1, {SPORTS},
             "Late penalty sends the home side into the football cup final",
             "A stoppage-time penalty settled a tense semi-final, giving the club its"
             " first cup final in a decade."),
    _article(10, 4, {SPORTS},
             "Striker's hat-trick takes the league leaders five points clear",
             "Three second-half goals from the striker extended the leaders' advantage"
             " at the top of the football league."),
    _article(11, 8, {SPORTS},
             "Football club appoints a new manager after a poor start",
             "The board turned to a former midfielder to lift a squad that has won two"
             " of its first ten league matches."),
    _article(12, 14, {SPORTS},
             "Teenage goalkeeper keeps a sixth straight clean sheet",
             None),
    _article(13, 2, {SPORTS},
             "Opener scores a century as the cricket test ends in a draw",
             "Rain shortened the final day, but the opening batter's century was the"
             " highlight of a high-scoring test match."),
    _article(14, 6, {SPORTS},
             "Tennis champion withdraws from the season finale with a wrist injury",
             "The world number two said the injury needs rest and will miss the last"
             " tournament of the year."),
    _article(15, 10, {SPORTS},
             "Formula One team confirms its drivers for next season",
             "The team kept its race winner and promoted a reserve driver after a"
             " strong junior championship."),
    _article(16, 25, {SPORTS},
             "Marathon moves its start time to avoid the afternoon heat",
             "Organisers said the earlier start protects runners after several needed"
             " treatment for heat exhaustion last year."),
    _article(17, 1, {BUSINESS},
             "Central bank holds interest rates and hints at cuts next year",
             "Policymakers kept borrowing costs unchanged but said slowing inflation"
             " could allow lower rates in the spring."),
    _article(18, 3, {BUSINESS},
             "Shares rise as inflation slows for a third month",
             "Stock markets gained after consumer prices rose less than expected,"
             " lifting hopes for cheaper borrowing."),
    _article(19, 7, {BUSINESS},
             "Retail chain closes stores as shoppers move online",
             "The company will shut forty stores and invest in delivery after online"
             " sales passed half of its revenue."),
    _article(20, 11, {BUSINESS, TECHNOLOGY},
             "Startup raises funding for payment software aimed at small shops",
             "Investors backed the company's card readers and accounting tools for"
             " independent retailers."),
    _article(21, 16, {BUSINESS},
             "Oil prices fall on weaker demand forecasts",
             "Crude prices dropped after forecasters cut their estimates of fuel"
             " demand for next year."),
    _article(22, 4, {BUSINESS, SCIENCE},
             "Record investment flows into solar and wind projects",
             "Renewable energy funds attracted record sums as the cost of solar panels"
             " and wind turbines kept falling."),
    _article(23, 2, {SCIENCE},
             "Arctic sea ice reaches its lowest autumn extent on record",
             "Satellite measurements show the ice shrinking faster than climate models"
             " projected, scientists warned."),
    _article(24, 6, {SCIENCE},
             "Warming oceans drive widespread coral bleaching",
             "Researchers linked rising sea temperatures to bleaching across reefs in"
             " three oceans this year."),
    _article(25, 9, {SCIENCE},
             "Space telescope captures the atmosphere of a distant planet",
             "Astronomers detected water vapour and carbon dioxide in the atmosphere"
             " of a planet orbiting a nearby star."),
    _article(26, 13, {SCIENCE},
             "New battery chemistry could store solar power for days",
             "Engineers demonstrated an iron-air battery that stores renewable energy"
             " cheaply for longer than lithium cells."),
    _article(27, 18, {SCIENCE},
             "This year set to be the warmest on record, climate scientists say",
             "Global temperatures stayed above long-term averages for eleven straight"
             " months, driven by greenhouse gas emissions."),
    _article(28, 22, {SCIENCE},
             "Archaeologists uncover a Bronze Age settlement",
             "Excavations revealed houses, tools and pottery from a village occupied"
             " more than three thousand years ago."),
    _article(29, 5, {SCIENCE},
             "Heatwaves send more older people to hospital, study finds",
             "Hospital admissions rose sharply during heatwaves, and the authors"
             " expect the climate to make them more frequent."),
    _article(30, 1, {AI},
             "Hospitals trial artificial intelligence to read chest X-rays",
             "Radiologists will review scans flagged by the software to test whether"
             " it speeds up diagnosis."),
    _article(31, 3, {GENERAL_NEWS},
             "Doctors urge more sleep for teenagers",
             "A new guideline recommends at least eight hours a night and less screen"
             " time before bed."),
    _article(32, 8, {TECHNOLOGY},
             "Wearable sensor lets heart patients monitor their rhythm at home",
             "Patients wear the sensor for two weeks and doctors review the recordings"
             " remotely."),
    _article(33, 12, {GENERAL_NEWS},
             "Flu vaccination campaign begins ahead of winter",
             "Health officials urged older adults and pregnant women to book their"
             " vaccine early."),
    _article(34, 17, {TECHNOLOGY},
             "Telemedicine app expands remote consultations to rural clinics",
             "Patients in remote villages can now see specialists by video call"
             " through their local clinic."),
    _article(35, 21, {SCIENCE},
             "Daily walking linked to lower blood pressure",
             "People who walked ten thousand steps a day had lower blood pressure"
             " after six months."),
    _article(36, 24, {AI},
             "Machine learning model flags early signs of sepsis",
             "A model trained on patients' vital signs warned clinicians of sepsis"
             " hours before standard checks."),
    # --- History articles (37 to 50): one user's history, others' candidates ----
    _article(37, 26, {AI},
             "Language models learn to write code from examples",
             "The study trained large language models on paired descriptions and"
             " programs to improve code generation."),
    _article(38, 27, {AI},
             "Training neural networks with less labelled data",
             "Self-supervised learning let the researchers train image models with a"
             " fraction of the usual labels."),
    _article(39, 28, {TECHNOLOGY, AI},
             "Benchmark compares open-source language models",
             "An independent benchmark tested open-source language models on"
             " reasoning, coding and translation tasks."),
    _article(40, 23, {SPORTS},
             "Veteran wins the golf open by two strokes",
             "A final-round birdie run gave the veteran a first major title in eight"
             " years."),
    _article(41, 19, {SPORTS},
             "City rivals share the points in a football thriller",
             "Two late goals rescued a draw in the derby, keeping both clubs in the"
             " race for the football league title."),
    _article(42, 20, {SPORTS},
             "Football club signs a midfielder before the transfer deadline",
             "The club paid a record fee for the midfielder, who scored ten league"
             " goals last season."),
    _article(43, 21, {SPORTS},
             "Which football clubs will avoid relegation?",
             "With ten matches left, five clubs are separated by three points at the"
             " bottom of the football league table."),
    _article(44, 22, {SPORTS},
             "Cycling team withdraws from the tour after crashes",
             "Three riders were taken to hospital, and the team said it could not"
             " continue with the remaining riders."),
    _article(45, 24, {SCIENCE},
             "Glaciers retreat faster as the climate warms",
             "Mountain glaciers lost more ice this decade than in the whole of the"
             " last century, a climate survey found."),
    _article(46, 26, {SCIENCE},
             "Wildfire seasons grow longer in a warming climate",
             "Hotter, drier summers have lengthened the wildfire season across three"
             " continents, researchers reported."),
    _article(47, 28, {SCIENCE, BUSINESS},
             "Carbon emissions from energy rose again last year",
             "Coal and gas use pushed energy-related emissions to a new high despite"
             " record growth in solar power."),
    _article(48, 19, {TECHNOLOGY},
             "Smartwatch app detects an irregular heartbeat",
             "The app uses the watch's sensor to alert wearers to a possible"
             " arrhythmia and suggests seeing a doctor."),
    _article(49, 23, {TECHNOLOGY},
             "Hospitals move patient records to a shared digital system",
             "Doctors across the region can now see test results and prescriptions"
             " in one electronic health record."),
    _article(50, 25, {GENERAL_NEWS},
             "Celebrity diet trend lacks scientific evidence",
             "Nutrition experts said the diet's claims about detox and weight loss"
             " are not supported by studies."),
)
# fmt: on

USERS: Final = (
    EvaluationUser(
        name="ml_practitioner",
        interests=(
            "Builds and trains machine learning models: wants technical machine"
            " learning research, tools and hardware, not policy or general news."
        ),
        preferred_category_ids=frozenset({AI}),
        feedback={37: LIKE, 38: LIKE, 40: DISLIKE},
        opens=_opens((37, 20), (38, 18), (39, 10)),
        relevant_article_ids=frozenset({1, 2, 3, 4, 36}),
    ),
    EvaluationUser(
        name="football_fan",
        interests="Follows football closely; not interested in other sports.",
        preferred_category_ids=frozenset({SPORTS}),
        feedback={41: LIKE, 42: LIKE, 44: DISLIKE},
        opens=_opens((41, 15), (42, 12), (43, 8)),
        relevant_article_ids=frozenset({9, 10, 11, 12}),
    ),
    EvaluationUser(
        name="new_business_reader",
        interests=(
            "New user who selected Business at sign-up and has no activity yet:"
            " wants economy, markets and company news."
        ),
        preferred_category_ids=frozenset({BUSINESS}),
        feedback={},
        opens=(),
        relevant_article_ids=frozenset({8, 17, 18, 19, 20, 21, 22}),
    ),
    EvaluationUser(
        name="climate_follower",
        interests=(
            "Selected no category; reads about climate change and clean energy."
        ),
        preferred_category_ids=frozenset(),
        feedback={46: LIKE},
        opens=_opens((45, 14), (46, 12), (47, 9)),
        relevant_article_ids=frozenset({22, 23, 24, 26, 27, 29}),
    ),
    EvaluationUser(
        name="digital_health",
        interests=(
            "Selected Technology; interested in technology used in medicine,"
            " not other technology news or general wellness advice."
        ),
        preferred_category_ids=frozenset({TECHNOLOGY}),
        feedback={48: LIKE, 50: DISLIKE},
        opens=_opens((48, 10), (49, 6)),
        relevant_article_ids=frozenset({30, 32, 34, 36}),
    ),
)

DATASET: Final = EvaluationDataset(
    now=EVALUATION_NOW, categories=CATEGORIES, articles=ARTICLES, users=USERS
)
