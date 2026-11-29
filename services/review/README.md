# services/review

Human review of segments. For the prototype, the review tool is served as admin routes
inside `services/api` (`/admin/review-queue`, `/admin/segments/{id}/review`) to avoid a
separate deployable. This directory is reserved in case it is split out later.
