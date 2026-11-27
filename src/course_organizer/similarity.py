"""Local, reference-only TF-IDF course prediction for one active quarter.

For a file, capture its regular_identity, use that snapshot for extract_document
and hash_file, and hash only inputs within MAX_DOCUMENT_BYTES. Pass the full-file
SHA-256 to build_course_profiles(exclude_content_identity=digest) and to
predict_course(candidate_content_identity=digest). Excluding at build time lets
other documents fill the sample slots. Without a digest, exact-byte exclusion
cannot be verified. Edited copies, partial overlaps, and train/test leakage from
related documents can remain even when a digest is available.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import islice

from scipy.sparse import csr_matrix  # type: ignore[import-untyped]
from sklearn.feature_extraction.text import (  # type: ignore[import-untyped]
    ENGLISH_STOP_WORDS,
    TfidfVectorizer,
)
from sklearn.preprocessing import normalize  # type: ignore[import-untyped]

from course_organizer._compat import StrEnum
from course_organizer.content import (
    MAX_EXTRACTED_CHARACTERS,
    MAX_METADATA_CHARACTERS,
    DocumentFormat,
    ExtractionResult,
    ExtractionStatus,
)
from course_organizer.profiles import (
    MAX_CHARACTERS_PER_SAMPLE,
    MAX_COURSES_PER_BUILD,
    MAX_SAMPLES_PER_COURSE,
    MIN_DOCUMENTS,
    CourseProfile,
    ProfileCoverage,
    ProfileStatus,
)

# Require a short passage's worth of distinct words, then enough corpus and
# leading-course overlap to avoid rewarding an isolated familiar term. The
# cosine floor guards against a diffuse match and the margin guards against
# close competitors. These are heuristic defaults without probability calibration.
MIN_CANDIDATE_WORDS = 8  # Distinct words after filtering.
MIN_KNOWN_WORDS = 3  # Also required in the winning course's shared vocabulary.
MIN_VOCABULARY_COVERAGE = 0.20
MIN_SIMILARITY = 0.25
MIN_MARGIN = 0.08
MAX_VOCABULARY = 16_000
MAX_SHARED_TERMS = 8
MAX_SECTIONS = 16
SECTION_WORDS = 240

_TOKEN = re.compile(r"[^\W_]+|[^\s]")
_CODE = re.compile(r"([A-Z]+)([0-9]+)([A-Z]?)")
_STOP_WORDS = ENGLISH_STOP_WORDS | {
    "assignment",
    "assignments",
    "class",
    "course",
    "deadline",
    "email",
    "grade",
    "grades",
    "grading",
    "homework",
    "instructor",
    "lecture",
    "office",
    "page",
    "pages",
    "policy",
    "rubric",
    "semester",
    "student",
    "students",
    "submission",
    "submit",
    "syllabus",
}


class PredictionStatus(StrEnum):
    RECOMMENDED = "recommended"
    INSUFFICIENT_CONTENT = "insufficient_content"
    NO_USABLE_PROFILES = "no_usable_profiles"
    INSUFFICIENT_OVERLAP = "insufficient_overlap"
    WEAK_SIMILARITY = "weak_similarity"
    AMBIGUOUS = "ambiguous"
    SINGLE_USABLE_PROFILE = "single_usable_profile"


@dataclass(frozen=True)
class VocabularyCoverage:
    """Distinct filtered candidate words retained in the reference vocabulary."""

    known_words: int
    total_words: int

    @property
    def fraction(self) -> float:
        return self.known_words / self.total_words if self.total_words else 0.0


@dataclass(frozen=True)
class SharedTerm:
    term: str
    contribution: float


@dataclass(frozen=True)
class CourseSimilarity:
    course_code: str
    similarity: float
    shared_terms: tuple[SharedTerm, ...]


@dataclass(frozen=True)
class UnavailableProfile:
    course_code: str
    profile_status: ProfileStatus
    coverage: ProfileCoverage
    explanation: str


@dataclass(frozen=True)
class CoursePrediction:
    status: PredictionStatus
    recommended_course: str | None
    ranked_similarities: tuple[CourseSimilarity, ...]
    margin: float | None
    vocabulary_coverage: VocabularyCoverage
    unavailable_profiles: tuple[UnavailableProfile, ...]
    explanation: str


def _course_codes(profiles: Sequence[CourseProfile]) -> re.Pattern[str]:
    patterns = []
    for profile in profiles:
        match = _CODE.fullmatch(profile.course_code)
        if match:
            patterns.append(r"[\s‐‑–—-]*".join(part for part in match.groups() if part))
    return re.compile(
        rf"(?<!\w)(?:{'|'.join(sorted(set(patterns)))})(?!\w)" if patterns else r"(?!)",
        re.IGNORECASE,
    )


def _features(text: str, codes: re.Pattern[str]) -> tuple[str, ...]:
    lines = codes.sub(" . ", text).casefold().splitlines()
    features = []
    for line in dict.fromkeys(" ".join(line.split()) for line in lines):
        previous = ""
        for word in _TOKEN.findall(line):
            if not (3 <= len(word) <= 40 and word.isalpha()) or word in _STOP_WORDS:
                previous = ""
                continue
            features.append(word)
            if previous:
                features.append(f"{previous} {word}")
            previous = word
    return tuple(sorted(features))


def _words(features: Sequence[str]) -> set[str]:
    return {term for term in features if " " not in term}


def _analyzed_document(features: tuple[str, ...]) -> tuple[str, ...]:
    return features


def _fit_reference(
    documents: dict[str, tuple[tuple[str, ...], ...]],
) -> tuple[TfidfVectorizer, csr_matrix, dict[tuple[str, ...], int]]:
    # Standard smoothed document-frequency IDF on pooled, distinct feature bags.
    # Broadly sampled courses can still influence IDF and vocabulary selection
    # more than narrowly sampled ones. Centroids use separate, normalized means.
    rows = dict.fromkeys(document for group in documents.values() for document in group)
    vectorizer = TfidfVectorizer(
        analyzer=_analyzed_document,
        sublinear_tf=True,
        smooth_idf=True,
        norm="l2",
        max_features=MAX_VOCABULARY,
    )
    matrix = vectorizer.fit_transform(rows)
    return vectorizer, matrix, {document: index for index, document in enumerate(rows)}


def _section_agreement(
    text: str,
    page_starts: tuple[int, ...],
    codes: re.Pattern[str],
    vectorizer: TfidfVectorizer,
    course_vectors: dict[str, tuple[csr_matrix, csr_matrix]],
    course_words: dict[str, set[str]],
    vocabulary: set[str],
) -> list[str]:
    """Collect decisive local matches from distinct passages in sampled text."""
    starts = page_starts or (0,)
    sections: list[str] = []
    for start, end in zip(starts, (*starts[1:], len(text)), strict=True):
        for paragraph in re.split(r"\n[ \t]*\n", text[start:end]):
            tokens = list(re.finditer(r"\S+", paragraph))
            boundaries = [0]
            boundaries.extend(
                match.start() for match in tokens[SECTION_WORDS::SECTION_WORDS]
            )
            sections.extend(
                paragraph[left:right]
                for left, right in zip(
                    boundaries, (*boundaries[1:], len(paragraph)), strict=True
                )
                if right > left
            )

    # Spread the comparison slots over the document, including the last section.
    if len(sections) > MAX_SECTIONS:
        sections = [
            sections[index * (len(sections) - 1) // (MAX_SECTIONS - 1)]
            for index in range(MAX_SECTIONS)
        ]
    votes = []
    seen: list[set[str]] = []
    for section in sections:
        features = _features(section, codes)
        words = _words(features)
        known = words & vocabulary
        if (
            len(known) < MIN_KNOWN_WORDS
            or len(known) / len(words) < MIN_VOCABULARY_COVERAGE
            or any(
                len(known & other) >= 0.65 * min(len(known), len(other))
                for other in seen
            )
        ):
            continue
        vector = vectorizer.transform([features])
        scores = sorted(
            (
                (
                    0.25 * float(vector.multiply(centroid).sum())
                    + 0.75 * float((vectors @ vector.T).max()),
                    course,
                )
                for course, (vectors, centroid) in course_vectors.items()
            ),
            reverse=True,
        )
        score, winner = scores[0]
        runner_score, runner = scores[1]
        if (
            score >= MIN_SIMILARITY
            and score - runner_score >= MIN_MARGIN
            and len((known & course_words[winner]) - course_words[runner])
            >= MIN_KNOWN_WORDS
        ):
            seen.append(known)
            votes.append(winner)
    return votes


def _title_references(
    candidate: ExtractionResult,
    profiles: Sequence[CourseProfile],
    excluded_digest: str | None,
) -> set[str]:
    """Recognize a distinctive PDF title cited by separate course documents."""
    metadata_title = (candidate.metadata.title or "")[:MAX_METADATA_CHARACTERS].strip()
    front = (
        candidate.text[:2048].splitlines()[:6]
        if candidate.file_format is DocumentFormat.PDF
        else []
    )
    titles: dict[tuple[str, ...], bool] = {}
    for title in (metadata_title, *front):
        words = tuple(re.findall(r"[^\W_]+", title.casefold()))
        if 3 <= len(words) <= 18 and len(set(words) - _STOP_WORDS) >= 3:
            titles.setdefault(words, title.strip() == metadata_title)
    if not titles:
        return set()
    separator = r"[^\w]+"
    alternatives = "|".join(
        rf"(?P<title{index}>{separator.join(map(re.escape, words))})"
        for index, words in enumerate(titles)
    )
    pattern = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)")
    metadata_matches = {
        f"title{index}"
        for index, from_metadata in enumerate(titles.values())
        if from_metadata
    }
    courses = set()
    for profile in profiles:
        citations = set()
        for sample in profile.samples[:MAX_SAMPLES_PER_COURSE]:
            digest = sample.content_identity.lower()
            if (
                digest == excluded_digest
                or sample.relative_path.parts[0] == "Textbooks"
            ):
                continue
            for line in sample.text[:MAX_CHARACTERS_PER_SAMPLE].splitlines():
                if (match := pattern.search(line.casefold())) is None:
                    continue
                prefix = line[: match.start()].casefold().strip()
                if re.search(
                    r"\b(?:required (?:textbook|reading|text)|course textbook)\s*[:–—-]\s*$",
                    prefix,
                ):
                    courses.add(profile.course_code)
                if match.lastgroup in metadata_matches and (
                    prefix or line[match.end() :].strip(" .\"'")
                ):
                    citations.add(digest)
        if len(citations) >= 2:
            courses.add(profile.course_code)
    return courses


def predict_course(
    candidate: ExtractionResult,
    profiles: Sequence[CourseProfile],
    *,
    candidate_content_identity: str | None = None,
) -> CoursePrediction:
    """Rank eligible profiles by cosine similarity and apply heuristic gates.

    Supply the active-quarter profiles from build_course_profiles. File paths
    and metadata contribute no vector features. Exact title citations can
    corroborate a close comparison. A single usable course can be scored,
    but a recommendation requires a runner-up for comparison. A supplied digest
    also filters samples here in case they survive in prebuilt profiles.
    """
    if candidate_content_identity is not None:
        if re.fullmatch(r"[0-9a-fA-F]{64}", candidate_content_identity) is None:
            raise ValueError("Expected a full SHA-256 hexadecimal content identity.")
        candidate_content_identity = candidate_content_identity.lower()

    codes = _course_codes(profiles)
    documents: dict[str, tuple[tuple[str, ...], ...]] = {}
    unavailable = []

    def mark_unavailable(profile: CourseProfile, explanation: str) -> None:
        unavailable.append(
            UnavailableProfile(
                profile.course_code, profile.status, profile.coverage, explanation
            )
        )

    eligible_profiles = {}
    for profile in sorted(profiles, key=lambda item: item.course_code):
        if profile.status is not ProfileStatus.READY:
            mark_unavailable(profile, profile.explanation or "Profile is unavailable.")
            continue
        if len(documents) >= MAX_COURSES_PER_BUILD:
            mark_unavailable(profile, "The similarity course limit was reached.")
            continue

        identities = set()
        unique_documents: dict[tuple[str, ...], None] = {}
        for sample in islice(profile.samples, MAX_SAMPLES_PER_COURSE):
            identity = sample.content_identity.lower()
            if identity == candidate_content_identity or identity in identities:
                continue
            identities.add(identity)
            features = _features(sample.text[:MAX_CHARACTERS_PER_SAMPLE], codes)
            if len(_words(features)) >= MIN_KNOWN_WORDS:
                unique_documents[features] = None
        if len(unique_documents) < MIN_DOCUMENTS:
            mark_unavailable(profile, "Too few distinct samples retain usable words.")
            continue
        documents[profile.course_code] = tuple(unique_documents)
        eligible_profiles[profile.course_code] = profile

    features = (
        _features(candidate.text[:MAX_EXTRACTED_CHARACTERS], codes)
        if candidate.status is ExtractionStatus.SUCCESS
        else ()
    )
    words = _words(features)
    vocabulary_coverage = VocabularyCoverage(0, len(words))
    ranking: tuple[CourseSimilarity, ...] = ()
    margin = None

    def result(status: PredictionStatus, explanation: str) -> CoursePrediction:
        return CoursePrediction(
            status,
            ranking[0].course_code if status is PredictionStatus.RECOMMENDED else None,
            ranking,
            margin,
            vocabulary_coverage,
            tuple(sorted(unavailable, key=lambda item: item.course_code)),
            explanation,
        )

    # A capped vocabulary can erase the evidence for a very small course.
    # Refit after each removal so final IDF uses only rankable courses.
    while documents:
        vectorizer, matrix, rows = _fit_reference(documents)
        vocabulary = set(vectorizer.vocabulary_)
        retained = {
            course: tuple(
                document
                for document in group
                if len(_words(document) & vocabulary) >= MIN_KNOWN_WORDS
            )
            for course, group in documents.items()
        }
        removed = [
            course for course, group in retained.items() if len(group) < MIN_DOCUMENTS
        ]
        if not removed:
            break
        for course in removed:
            mark_unavailable(
                eligible_profiles[course],
                "Too few samples retain evidence within the bounded vocabulary.",
            )
            del documents[course]

    if len(words) < MIN_CANDIDATE_WORDS:
        if documents:
            vocabulary_coverage = VocabularyCoverage(
                len(words & vocabulary), len(words)
            )
        return result(
            PredictionStatus.INSUFFICIENT_CONTENT,
            f"At least {MIN_CANDIDATE_WORDS} distinct usable candidate words are required.",
        )
    if not documents:
        return result(
            PredictionStatus.NO_USABLE_PROFILES, "No course has enough usable evidence."
        )

    known_words = words & vocabulary
    vocabulary_coverage = VocabularyCoverage(len(known_words), len(words))
    candidate_vector = vectorizer.transform([features])
    labels = vectorizer.get_feature_names_out()
    scores = []
    shared_word_counts = {}
    course_vectors = {}
    course_words = {}
    for course, group in retained.items():
        vectors = matrix[[rows[document] for document in group]]
        mean_weights = csr_matrix([[1.0 / len(group)] * len(group)])
        centroid = normalize(mean_weights @ vectors, norm="l2")
        course_vectors[course] = (vectors, centroid)
        course_words[course] = set().union(*(_words(document) for document in group))
        positive = candidate_vector.multiply(centroid).tocsr()
        score = round(min(1.0, max(0.0, float(positive.sum()))), 12)
        terms = [
            SharedTerm(str(labels[index]), float(weight))
            for index, weight in zip(positive.indices, positive.data, strict=True)
            if weight > 0
        ]
        shared_word_counts[course] = sum(" " not in term.term for term in terms)
        terms.sort(key=lambda term: (-term.contribution, term.term))
        scores.append(CourseSimilarity(course, score, tuple(terms[:MAX_SHARED_TERMS])))

    ranking = tuple(
        sorted(scores, key=lambda score: (-score.similarity, score.course_code))
    )
    best = ranking[0]
    if len(ranking) > 1:
        margin = round(best.similarity - ranking[1].similarity, 12)

    if (
        len(known_words) < MIN_KNOWN_WORDS
        or vocabulary_coverage.fraction < MIN_VOCABULARY_COVERAGE
        or shared_word_counts[best.course_code] < MIN_KNOWN_WORDS
    ):
        return result(
            PredictionStatus.INSUFFICIENT_OVERLAP,
            "Too little candidate vocabulary overlaps the references or the leading course.",
        )
    if best.similarity < MIN_SIMILARITY:
        return result(
            PredictionStatus.WEAK_SIMILARITY,
            "No course reaches the minimum cosine similarity.",
        )
    if margin is None:
        return result(
            PredictionStatus.SINGLE_USABLE_PROFILE,
            "Only one course has usable evidence, so there is no competing score.",
        )
    votes = _section_agreement(
        candidate.text[:MAX_EXTRACTED_CHARACTERS],
        candidate.page_starts,
        codes,
        vectorizer,
        course_vectors,
        course_words,
        vocabulary,
    )
    if len(set(votes)) > 1:
        return result(
            PredictionStatus.AMBIGUOUS,
            "Different candidate sections support different courses.",
        )
    if margin < MIN_MARGIN:
        references = _title_references(
            candidate, tuple(eligible_profiles.values()), candidate_content_identity
        )
        if references == {best.course_code} and set(votes) <= references:
            return result(
                PredictionStatus.RECOMMENDED,
                "The leading course uniquely cites the document title.",
            )
        if votes.count(best.course_code) >= 2:
            return result(
                PredictionStatus.RECOMMENDED,
                "Multiple distinct candidate sections support the leading course.",
            )
        return result(
            PredictionStatus.AMBIGUOUS,
            "The leading courses are too close in cosine similarity.",
        )
    return result(
        PredictionStatus.RECOMMENDED,
        "The leading course meets the vocabulary, similarity, and separation criteria.",
    )
