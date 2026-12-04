#!/usr/bin/env bash
# review-threads.sh list <repo-dir> <pr>...          -> JSON array of UNRESOLVED review threads
# review-threads.sh reply <repo-dir> <threadId> <body-file>
# Never resolves threads (the guard hook blocks resolveReviewThread anyway).
set -euo pipefail
cmd=$1; dir=$2; shift 2
cd "$dir"
OWNER=$(gh repo view --json owner --jq .owner.login); NAME=$(gh repo view --json name --jq .name)
case "$cmd" in
  list)
    for pr in "$@"; do
      gh api graphql -F owner="$OWNER" -F name="$NAME" -F pr="$pr" -f query='
        query($owner:String!,$name:String!,$pr:Int!){repository(owner:$owner,name:$name){pullRequest(number:$pr){
          reviewThreads(first:100){nodes{id isResolved isOutdated path line
            comments(first:50){nodes{databaseId author{login} body createdAt}}}}}}}' \
        --jq "[.data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved|not) | . + {pr: $pr}]"
    done | jq -s 'add // []' ;;
  reply)
    tid=$1; body=$(cat "$2")
    gh api graphql -F tid="$tid" -F body="$body" -f query='
      mutation($tid:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$tid,body:$body}){comment{url}}}' \
      --jq .data.addPullRequestReviewThreadReply.comment.url ;;
  *) echo "use list|reply" >&2; exit 2 ;;
esac
