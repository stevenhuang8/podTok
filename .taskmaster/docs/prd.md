<context>
# Overview

pod_tok is a hands-free, audio-only feed for the car. It plays one short spoken segment after another (a podcast chapter, a standalone audiobook excerpt, a short explainer), and a single "skip" moves to the next one, ranked for that listener. It borrows the For You feed model from TikTok, Reels and Shorts, but replaces taps and swipes with steering-wheel buttons and voice, and replaces watch time with listen time.

**Problem.** Drivers who want to learn something on the road pick one long podcast episode or audiobook before they pull out, then are stuck with it. Finding something better means looking at a phone, which is unsafe and in many places illegal. Nothing on the market gives them a lean-back stream of short, informational audio that adapts as they skip.

**Bet.** A feed that learns from every skip and completion within minutes finds what a person wants faster than search. Audio in the car fits this model even better, because the listener has no other way to browse.

**Platform assumption.** v1 is a phone app projected through Apple CarPlay and Android Auto (not a native in-car OS app). English, US market first. Podcasts only at launch (audiobooks deferred until licensing is sorted). Design targets a solo driver; passengers are not a target user in v1. No AI-generated explainers in v1.

**North star:** satisfied listening minutes per drive = minutes played that were not skipped within 30 s and not followed by a negative signal.

**Goals**
- A listener reaches content they finish within the first 3 items of a new session.
- Zero required glances at the screen to use the core loop.
- The feed visibly adapts within one drive: a skipped topic stops recurring within the next 2 items.

**Non-goals for v1:** music, live radio, live call-in shows, user-generated uploads, social features (comments, follows, sharing), video of any kind.

**Success metrics (v1 targets, to revisit after beta)**
| Metric | Definition | Target |
| --- | --- | --- |
| Satisfied minutes per drive | Played minutes minus items skipped before 30 s or marked "not for me" | 20 min on a 30 min drive |
| Early-skip rate | Share of items skipped in first 15 s | < 35% |
| Completion rate | Share of items played to >= 90% | > 45% |
| Time to first completion | Items played before first completed one, per session | <= 3 |
| Week-4 retention | Share of new users with a drive session in week 4 | 30% |
| Screen touches while moving | Touches/hour when vehicle speed > 0 | ~0 (any rise triggers safety review) |
| Voice command success | Commands understood and executed first try | 95% |

# Core Features

## 1. The feed (P0 unless noted)
- **Instant start:** pressing play starts the feed immediately from cached audio, with no menu.
- **Spoken intro:** each item opens with a 3-5 s spoken intro (show, topic, length), so the listener knows what they hear without looking.
- **Self-contained segments:** items are 3-15 minute standalone segments: a podcast chapter or a full short episode.
- **"Keep going":** at the end of a segment the listener can continue the full source episode from that point (the audio equivalent of following a creator). Strongest positive signal.
- **P1 Drive-aware sessions:** if a navigation destination is known, prefer items that finish before arrival and save position of unfinished items.
- **P1 Save for later:** queue the full source episode to a library browsed when parked.

## 2. Hands-free controls (P0)
| Input | Action | Ranking signal |
| --- | --- | --- |
| Steering-wheel next / "skip" | Next item | Skip + seconds played |
| Steering-wheel previous / "go back" | Rewind 15 s; twice returns to last item | Re-listen (positive) |
| Double-press next / "not for me" | Skip and down-rank this topic/show | Strong negative |
| "More like this" | Mark interest; keep playing | Strong positive |
| "Keep going" | Continue full episode | Strongest positive |
| "Save this" | Add source to library | Positive |
| "What is this?" | Repeat spoken intro | None |
| "Play something about <topic>" | Steer feed to a topic for this session | Session intent |

- Every control works through CarPlay and Android Auto media controls and their voice assistants (Siri, Google Assistant), plus an in-app voice mode behind a button press (wake by button, tolerant of road noise).
- Every voice action is confirmed with a short earcon or 1-2 word spoken confirmation, never a screen prompt.
- **P1** "Was that worth your time?" voice question at most once per drive, only when stopped or at end of a segment; answers train a calibration model.

## 3. Driver safety (P0 unless noted)
- No typing, scrolling lists or text longer than a title while moving. Use only CarPlay / Android Auto audio templates.
- Meet NHTSA visual-manual distraction guidelines (glances <= 2 s, <= 12 s per task; to verify) and Apple/Google car app review rules.
- Duck or pause for navigation prompts and phone calls, then resume without losing position (audio focus / audio session interruption handling).
- No content that relies on visuals ("as you can see on this chart"): flagged and excluded at ingestion.
- **P1** Lower content intensity in heavy traffic / bad weather if signals are available (research item).
- **P1** Family mode: explicit content off by default when a child profile or school-run pattern is set.

## 4. Onboarding and cold start (P0)
- Setup happens on the phone while parked: pick 3+ interests from ~20 topics; optionally import podcast subscriptions (OPML import or subscription list).
- Users who skip setup get a broad, popular, high-completion feed and personalize from their first skips.

## 5. Recommendation system
Retrieve -> lightweight rank -> heavy multi-task rank -> rerank (diversity, safety, rules), tuned so one skip changes the next item and the model catches up within minutes. Sized for ~1M segments.

- **Retrieval sources:** two-tower / embedding ANN near listener embeddings, trending/popular high-completion, items similar to past completions and "more like this", subscribed shows, exploration pool.
- **Multi-task ranker heads:** P(skip in first 15 s), P(listen >= 90%), P("keep going" or "save this"), P("not for me"), expected listen share (listen seconds / segment length).
- **Value formula (tunable product levers, A/B tested):**
  `Score = w1*P(finish) + w2*P(keep going) + w3*E[listen share] - w4*P(early skip) - w5*P(not for me) + freshness bonus + remaining-drive-time fit bonus`
- **Features.** Listener: topic embeddings from recent listens, skip history by topic, time of day, drive length, route type (commute vs trip). Segment: transcript embedding, topics/entities, speaker/show, audio quality, pace (wpm), needs-visuals flag, content age. Context: seconds into drive, items played this session.
- **Rerank rules:** never two items in a row from the same show; enforce topic diversity; drop "not for me" topics/shows for the session; family-mode explicit filter.
- **Real-time adaptation (two speeds):** on-device, rerank the cached queue after every skip (e.g. drop items near the skipped item in embedding space). Server-side, listener and segment embeddings update every 5-15 min from the event stream; heavy model retrains daily.
- **Exploration and cold start:** ~1 in 6 slots reserved for exploration (new show, adjacent topic, or fresh segment with < 1,000 listens). New segments start in a small test pool and graduate if their early-skip rate beats their topic's median.
- **Passive-listening correction:** weight active signals (keep going, more like this, rewinds) above passive completions; calibration model trained on "Was that worth your time?" answers.

## 6. Content ingestion (runs per new episode; target < 2 h from publish)
1. **Ingest:** pull podcast RSS feeds; check per-show rights flags (only shows that allow segmentation).
2. **Transcribe:** speech-to-text with speaker labels and word-level timestamps.
3. **Segment:** split at topic shifts using transcript embeddings and pauses, target 3-15 min; reject cuts that start mid-sentence or depend on earlier context ("as we said before").
4. **Enrich:** topics, entities, transcript embedding, explicit-language flag, needs-visuals flag, audio quality and loudness, speaking pace.
5. **Review:** automated policy/safety checks; human review queue for top shows and flagged items. Only reviewed segments enter the candidate pool.
6. **Intro:** write and synthesize the 3-5 s spoken intro (TTS).
7. **Publish:** transcode to Opus 32-64 kbps, normalize loudness, push to object storage/CDN, add segment embedding to retrieval index.

## 7. Event logging and privacy
Logged per item: item shown, intro heard, seconds played, skip with timestamp, completion, rewind, every voice command, drive start/end, vehicle-moving flag. Location kept coarse (no raw GPS); navigation destination used only on-device.

# User Experience

## Personas
| Persona | Drive pattern | Wants |
| --- | --- | --- |
| Daily commuter (primary) | 2 drives of 25-45 min, same route | Ideas, news analysis, business and science explainers |
| Rideshare/delivery driver | Many short legs over 6-10 h, frequent interruptions | Varied, interruptible pieces |
| Road-tripper | 2-8 h | Longer arcs, history, storytelling |
| Parent on school runs | 10-20 min, kids in back | Clean content by default, quick to pause |

## Driving context the product must assume
- Attention is on the road; listening is secondary and is cut off by navigation prompts, calls, merges.
- Sessions have a natural length (the drive); a shared destination gives approximate duration.
- Cabins are noisy; voice needs a button press or wake word and must tolerate road noise.
- Connectivity drops in tunnels/rural areas; the next 3-5 items must already be cached on the device.

## Key flows
1. **First run (parked, phone UI):** sign up -> pick 3+ of ~20 interest topics -> optional podcast subscription import -> family mode toggle -> done. Skippable.
2. **Drive session (car):** connect to CarPlay/Android Auto -> press play -> intro + segment plays -> listener skips / says commands -> each action confirmed by earcon -> queue reranks on-device -> new batch fetched in background.
3. **Keep going:** at segment end, "keep going" continues the full episode from the segment's end timestamp.
4. **Interruptions:** nav prompt ducks audio; phone call pauses and resumes at the same position.
5. **Library (parked, phone UI):** browse saved episodes, resume unfinished items, manage interests.

## UI/UX considerations
- Car UI uses only the CarPlay Now Playing / list templates and Android Auto media templates: title, show name, artwork, standard transport controls.
- Phone UI is for parked use only: onboarding, library, settings. While moving it shows only a minimal now-playing screen.
- Audio feedback (earcons, 1-2 word TTS confirmations) replaces all visual feedback while driving.
</context>
<PRD>
# Technical Architecture

> Stack choices below are assumptions made to produce an actionable plan; revise before implementation if needed.

## Repository layout (monorepo)
- `apps/mobile` - React Native (TypeScript) app with native modules for CarPlay (iOS, Swift) and Android Auto (Kotlin, Media3 `MediaLibraryService`).
- `services/api` - Python FastAPI service: auth, feed API, events API, library, onboarding.
- `services/ingest` - Python ingestion workers (RSS polling, transcription, segmentation, enrichment, intros, publish).
- `services/ranking` - Python ranking library + training jobs (candidate retrieval, multi-task ranker, rerank, online embedding updates).
- `services/review` - minimal internal web tool for human review of segments (can live inside the API as admin routes).
- `infra` - docker-compose for local dev (Postgres + pgvector, Redis, MinIO), IaC for cloud later.

## System components
| Component | Role | Target |
| --- | --- | --- |
| Feed API | Returns next ranked batch of 10 segments with audio URLs | < 300 ms p95 |
| Retrieval index (ANN) | Candidates near listener embeddings (pgvector HNSW for prototype; dedicated ANN later) | < 50 ms |
| Feature store | Listener and segment features (Redis for online, Postgres for offline) | Updated within 5 min of an event |
| Event pipeline | Streams plays, skips, seconds played, voice commands to storage + training (Redis Streams in prototype; Kafka later) | < 1 min end to end |
| Online trainer | Updates sparse/listener embeddings continuously; daily dense retrain | Embedding sync every 5-15 min |
| On-device queue | Caches 3-5 upcoming items, reranks locally after skips | Next item starts < 1 s, offline too |
| CDN / object storage | Serves Opus audio files (S3/MinIO + CDN) | Playback start < 500 ms on LTE |

## Data models (core)
- `User` (id, auth, created_at, family_mode, onboarding_completed)
- `UserInterest` (user_id, topic_id, weight, source: onboarding|implicit)
- `Topic` (~20 top-level topics + finer-grained tags)
- `Show` (id, rss_url, title, publisher, rights_allows_segmentation, explicit, top_show flag)
- `Episode` (id, show_id, guid, title, published_at, audio_url, duration, transcript_status)
- `Transcript` (episode_id, words with timestamps and speaker labels)
- `Segment` (id, episode_id, start_ms, end_ms, duration, title, topics, entities, embedding vector, explicit, needs_visuals, pace_wpm, loudness, quality_score, cut_quality_score, review_status, pool: test|main, intro_text, intro_audio_url, audio_url, listen_count)
- `DriveSession` (id, user_id, started_at, ended_at, expected_duration, route_type, session_intent_topic)
- `PlaybackEvent` (id, session_id, user_id, segment_id, type: shown|intro_heard|play|skip|complete|rewind|voice_command|not_for_me|more_like_this|keep_going|save|survey_answer, position_ms, seconds_played, vehicle_moving, ts)
- `LibraryItem` (user_id, episode_id, position_ms, saved_at)
- `ListenerEmbedding` (user_id, vector, updated_at)

## APIs
- `POST /auth/*` - sign-up/sign-in (email or Sign in with Apple/Google).
- `GET /topics`, `POST /onboarding` (interests, OPML import, family mode).
- `POST /sessions` (start drive; optional expected duration, route type) / `PATCH /sessions/{id}` (end, intent).
- `GET /feed?session_id=&exclude=&limit=10` - ranked batch with audio + intro URLs, metadata, segment embeddings (compact) for on-device rerank.
- `POST /events` - batched event upload (offline-tolerant, idempotent event ids).
- `GET /episodes/{id}/continue?from_ms=` - "keep going" stream info.
- `GET/POST/DELETE /library`.
- Admin: `GET /admin/review-queue`, `POST /admin/segments/{id}/review`, show rights management, ranking weight config.

## Integrations
- Podcast RSS feeds (podcast index / direct RSS); OPML import.
- Speech-to-text with word timestamps + diarization (e.g. WhisperX / faster-whisper self-hosted, or a hosted STT API).
- Text embeddings (sentence-transformers or hosted embedding API).
- LLM (Claude) for topic/entity enrichment, context-dependence and needs-visuals detection, cut-quality scoring, and intro script writing.
- TTS for intros and voice confirmations.
- ffmpeg for transcode (Opus 32-64 kbps) and EBU R128 loudness normalization.
- iOS: CarPlay audio app entitlement, `CPNowPlayingTemplate`/`CPListTemplate`, `MPRemoteCommandCenter`, `AVAudioSession` interruptions, Siri/App Intents for media commands.
- Android: Media3 `MediaLibraryService` + `MediaSession` for Android Auto, audio focus handling, Google Assistant media intents.

## Infrastructure
- Local: docker-compose (Postgres 16 + pgvector, Redis, MinIO).
- Cloud (later): managed Postgres, Redis, object storage + CDN, container hosting for API and workers, GPU workers for transcription, job queue (Redis-backed, e.g. RQ/Celery/Arq).
- Observability: structured logs, metrics dashboards for the v1 metrics table (early-skip rate, completion rate, satisfied minutes, screen touches while moving, voice command success).

# Development Roadmap

## Phase 1 - Prototype (parked use only)
Goal: segment 500 episodes from 50 shows, simple ranker, phone UI; validate segment length and intros with 20 users.
- Monorepo scaffolding, docker-compose dev environment, CI with lint + tests.
- Database schema and migrations for all core models.
- Ingestion pipeline end-to-end: RSS ingest with rights flags -> transcription with word timestamps and speakers -> topic-shift segmentation (3-15 min) with mid-sentence and context-dependence rejection -> enrichment (topics, entities, embeddings, explicit, needs-visuals, pace, loudness) -> automated review checks + simple human review tool -> intro script + TTS -> Opus transcode, loudness normalization, upload, embedding indexing.
- Seed catalog tooling: list of 50 shows, batch backfill of 500 episodes.
- Backend API: auth, topics, onboarding, sessions, feed, events, keep-going, library.
- Simple ranker: retrieval from pgvector ANN + popular + subscriptions; heuristic value formula using onboarding interests, session skips and topic similarity; rerank rules (no same show twice in a row, topic diversity, not-for-me suppression, family filter); 1-in-6 exploration slot; cold-start popular feed.
- Mobile app (phone UI): onboarding, feed player with spoken intros, skip / back / not-for-me / more-like-this / keep-going / save / what-is-this buttons, library, settings; background audio playback; on-device cache of 3-5 items with offline playback; on-device rerank after skips; event logging with offline batching.
- Analytics: compute v1 metrics from events; basic dashboard.

## Phase 2 - Closed beta in cars (500 drivers)
Gate: early-skip rate < 40% and no safety issues.
- CarPlay integration (audio templates, now playing, remote commands, steering-wheel next/prev, double-press next = not for me).
- Android Auto integration (Media3 MediaLibraryService, media session, transport controls).
- Voice: Siri / Google Assistant media intents plus in-app push-to-talk voice mode with noise-tolerant command recognition for the full command table; earcon and 1-2 word TTS confirmations.
- Audio focus / interruption handling: duck for nav prompts, pause for calls, resume at position.
- Vehicle-moving detection; lock phone UI to minimal now-playing while moving; screen-touch-while-moving metric.
- Near-real-time ranking: event stream -> online listener embedding updates every 5-15 min; feature store updates within 5 min.
- Multi-task ranker (first version, e.g. gradient boosted trees per head) trained on beta events; tunable weights config.
- Test-pool graduation for new segments based on early-skip rate vs topic median.
- Drive-aware sessions (destination duration -> prefer items that fit; save position of unfinished).
- "Was that worth your time?" voice survey (once per drive, only when stopped or at segment end) and storage of answers.
- Family mode with child profile / school-run detection.

## Phase 3 - Public launch (US)
Gate: week-4 retention >= 25%.
- Full ranking stack: lightweight first-stage ranker + heavy multi-task neural ranker on top 100, daily dense retrain, A/B testing framework for value-formula weights.
- Survey-trained calibration model to correct passive listening.
- Cut-quality scoring model; human-reviewed boundaries for top shows at scale.
- Ads between segments (free tier) and paid tier (no ads); subscriptions/billing.
- Creator dashboard (plays, keep-going conversions) and revenue share reporting.
- Scale-out: Kafka event pipeline, dedicated ANN index, CDN, autoscaling workers; ingestion < 2 h from publish.
- App store / CarPlay / Android Auto review compliance and NHTSA guideline verification.

## Phase 4 - Expansion (out of scope for detailed tasks now)
- Audiobook partner deliveries and "preview" excerpts linking to purchase.
- Android Automotive native app.
- Additional languages.
- Heavy-traffic / bad-weather intensity adjustment (after research).

# Logical Dependency Chain
1. **Foundation:** monorepo, dev environment, CI, database schema. Everything else depends on this.
2. **Content first:** RSS ingest -> transcription -> segmentation -> enrichment -> review -> intro -> publish. Without real segments there is nothing to play or rank. Build each stage as an independently runnable job so it can be tested in isolation.
3. **Seed catalog:** run the pipeline over 50 shows / 500 episodes to produce a usable candidate pool.
4. **Backend API:** auth, topics, onboarding, sessions, events, then feed (depends on segments + embeddings existing).
5. **Simple ranker:** retrieval + heuristic scoring + rerank rules + exploration + cold start, behind the feed API.
6. **Mobile phone app (fastest visible result):** player that plays intro + segment from the feed, controls, events, cache, on-device rerank, onboarding, library. This yields the Phase 1 prototype usable by 20 parked users.
7. **Metrics:** compute v1 metrics from events so the prototype can be evaluated.
8. **Car integration:** CarPlay and Android Auto on top of the existing player, then interruption handling, then voice commands and confirmations, then moving-vehicle safety lock.
9. **Learning loop:** event stream -> online embeddings -> feature store -> trained multi-task ranker -> test-pool graduation -> surveys and calibration.
10. **Launch features:** drive-aware sessions, family mode, ads/paid tier, creator dashboard, scale-out infra.

# Risks and Mitigations
| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| Content rights | Segmenting and re-sequencing audio may breach licenses | Per-show rights flag enforced at ingest; start with RSS podcasts that allow it plus revenue share; audiobooks deferred |
| Distraction liability | Screen use while moving invites regulatory/legal exposure | Car audio templates only; moving-vehicle UI lock; safety metrics in every release review |
| Sparse signals | 3-15 min items give few labels per session | Skip timing, first-15 s exit rate, voice surveys, cross-user content embeddings |
| Bad segment cuts | Clips starting mid-thought get skipped for the wrong reason | Mid-sentence and context-dependence rejection, cut-quality scoring, human review for top shows |
| Creator backlash | Podcasters may see clips as lost downloads | Every "keep going" counts as a play; creator dashboard |
| Passive listening bias | Silence is not approval | Weight active signals higher; calibrate with surveys |
| Voice recognition in noisy cabins | Missed commands frustrate and distract | Prefer steering-wheel buttons and OS assistants; push-to-talk; small fixed command grammar; measure first-try success |
| Transcription/LLM cost at scale | Per-episode processing cost | Self-hosted STT on GPU workers; cache enrichment; process only rights-cleared shows |
| CarPlay entitlement / store review delays | Can block beta | Apply for CarPlay audio entitlement early; follow template rules strictly |

# Appendix

## Open questions (defaults assumed in this PRD)
- Audiobooks at launch? -> Assumed podcasts only until licensing is sorted.
- Generate own AI-narrated explainers to fill catalog gaps? -> Assumed no for v1.
- Passengers a target user? -> Assumed solo driver only.

## Assumptions to confirm
- Phone app on CarPlay and Android Auto first; Android Automotive later.
- English, US first.
- Free with ads between segments, plus paid tier with no ads.
- Segments of 3-15 minutes are the right length.
- NHTSA figures (2 s glance, 12 s per task) to verify.

## Research references
- TikTok For You recommendation system transparency page and newsroom post: completion and skip as core labels; similarity check prevents back-to-back items from same source.
- ByteDance Monolith (arXiv 2209.07663): online training via streaming joiner, collisionless embedding tables, minutes-level parameter sync improves accuracy.
- Meta: Scaling Instagram Explore (2023): multi-source retrieval, two-stage ranking, weighted sum of predicted actions minus "see less".
- Meta: Adapting Facebook Reels RecSys with user feedback (2026): survey-trained model corrects engagement signals (+5.2% engagement in A/B).
- YouTube Help: How recommendations work; viewed-vs-swiped-away as key Shorts signal.
</PRD>
