-- Each current post belongs to exactly one source. A post can contain multiple roles.
-- Count each (source, vacancy) once, even after a repost or a digest.
WITH current_posts AS (
    SELECT r.channel_id, r.id, r.latest_key
    FROM posts AS p JOIN revisions AS r ON p.current_revision = r.id
), observations AS (
    SELECT p.channel_id, p.id AS revision, f.vacancy_id
    FROM current_posts AS p
    LEFT JOIN assessments AS a ON a.analysis_key = p.latest_key
    LEFT JOIN facts AS f ON f.id = a.fact_id
)
SELECT channel_id, COUNT(DISTINCT revision) AS posts,
       COUNT(vacancy_id) AS role_mentions,
       COUNT(DISTINCT vacancy_id) AS unique_roles
FROM observations GROUP BY channel_id ORDER BY channel_id
