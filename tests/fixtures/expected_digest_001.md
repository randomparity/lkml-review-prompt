# [PATCH v2 1/1] mm/hugetlb: fix refcount race

- Series: mm/hugetlb: fix refcount race|alice@example.org|linux-mm
- Revisions: v2
- Participants: Alice Dev <alice@example.org>, Bob Reviewer <bob@example.org>
- Paths: mm/hugetlb.c

## v2
#### patch: Alice Dev <alice@example.org> — 2024-01-15T10:00:00+00:00
Fix a refcount race in hugetlb teardown.

Signed-off-by: Alice Dev <alice@example.org>
---
 mm/hugetlb.c | 4 ++--
 1 file changed, 2 insertions(+), 2 deletions(-)

diff --git a/mm/hugetlb.c b/mm/hugetlb.c
index 1234567..89abcde 100644
--- a/mm/hugetlb.c
+++ b/mm/hugetlb.c
@@ -100,7 +100,7 @@ void put_hugetlb(struct page *p)
-	atomic_dec(&p->count);
+	atomic_dec_and_test(&p->count);

#### review: Bob Reviewer <bob@example.org> — 2024-01-15T12:00:00+00:00
> +	atomic_dec_and_test(&p->count);
This still races with the fault path.
