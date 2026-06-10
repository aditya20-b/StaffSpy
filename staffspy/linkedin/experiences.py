import json
import logging

import staffspy.utils.utils as utils
from staffspy.utils.exceptions import TooManyRequests
from staffspy.utils.models import Experience

logger = logging.getLogger(__name__)


class ExperiencesFetcher:
    def __init__(self, session):
        self.session = session
        self.endpoint = "https://www.linkedin.com/voyager/api/graphql?queryId=voyagerIdentityDashProfileComponents.277ba7d7b9afffb04683953cede751fb&queryName=ProfileComponentsBySectionType&variables=(tabIndex:0,sectionType:experience,profileUrn:urn%3Ali%3Afsd_profile%3A{employee_id},count:50)"

    def fetch_experiences(self, staff):
        ep = self.endpoint.format(employee_id=staff.id)
        res = self.session.get(ep)
        logger.debug(f"exps, status code - {res.status_code}")
        if res.reason == "INKApi Error":
            raise Exception(
                "Delete session file and log in again",
                res.status_code,
                res.text[:200],
                res.reason,
            )
        elif res.status_code == 429:
            return TooManyRequests("429 Too Many Requests")
        elif not res.ok:
            logger.debug(res.text[:200])
            return False
        try:
            res_json = res.json()
        except json.decoder.JSONDecodeError:
            logger.debug(res.text[:200])
            return False

        try:
            skills_json = res_json["data"][
                "identityDashProfileComponentsBySectionType"
            ]["elements"][0]["components"]["pagedListComponent"]["components"][
                "elements"
            ]
        except (KeyError, IndexError, TypeError) as e:
            logger.debug(res_json)
            return False

        staff.experiences = self.parse_experiences(skills_json)
        return True

    def parse_experiences(self, elements):
        exps = []
        for elem in elements:
            try:
                components = elem.get("components")
                if components is None:
                    continue

                entity = components.get("entityComponent")
                if entity is None:
                    continue

                sub_components = entity.get("subComponents")
                if (
                    sub_components is None
                    or len(sub_components.get("components", [])) == 0
                    or sub_components["components"][0].get("components") is None
                    or sub_components["components"][0]["components"].get(
                        "pagedListComponent"
                    )
                    is None
                ):

                    emp_type = start_date = end_date = None

                    caption = entity.get("caption")
                    duration = caption.get("text") if caption else None
                    if duration:
                        start_date, end_date = utils.parse_dates(duration)
                        from_date, to_date = utils.parse_duration(duration)
                        if from_date:
                            duration_parts = duration.split(" · ")
                            if len(duration_parts) > 1:
                                duration = duration_parts[1]

                    subtitle = entity.get("subtitle")
                    company = subtitle.get("text") if subtitle else None

                    titleV2 = entity.get("titleV2")
                    title_text = titleV2.get("text") if titleV2 else None
                    title = title_text.get("text") if title_text else None

                    metadata = entity.get("metadata")
                    location = metadata.get("text") if metadata else None

                    if company:
                        parts = company.split(" · ")
                        if len(parts) > 1:
                            company = parts[0]
                            emp_type = parts[-1].lower()

                    exp = Experience(
                        duration=duration,
                        title=title,
                        company=company,
                        emp_type=emp_type,
                        start_date=start_date,
                        end_date=end_date,
                        location=location,
                    )
                    exps.append(exp)
                else:
                    multi_exps = self.parse_multi_exp(entity)
                    exps += multi_exps

            except Exception as e:
                logger.exception(e)

        return exps

    @staticmethod
    def _nested(node, *path):
        """Safely walk a chain of dict keys, returning None if any link is missing."""
        cur = node
        for key in path:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(key)
        return cur

    def parse_multi_exp(self, entity):
        """Parse a company entry that holds multiple roles (promotions).

        Hardened against LinkedIn's variable payloads: previously this assumed the
        ``pagedListComponent`` and every per-role field were present, so a missing
        node raised ``TypeError``. The caller's ``try/except`` then swallowed it and
        dropped the whole experience entry — silently losing tenure for long-tenured
        / promoted members. We now guard every access and fall back to the
        company-level caption span when the per-role list is unavailable.
        """
        exps = []
        company = self._nested(entity, "titleV2", "text", "text")

        components = self._nested(entity, "subComponents", "components")
        role_elements = None
        if isinstance(components, list) and components:
            role_elements = self._nested(
                components[0], "components", "pagedListComponent", "components",
                "elements",
            )

        if isinstance(role_elements, list):
            for elem in role_elements:
                try:
                    ent = self._nested(elem, "components", "entityComponent")
                    if not isinstance(ent, dict):
                        continue
                    duration = self._nested(ent, "caption", "text")
                    title = self._nested(ent, "titleV2", "text", "text")
                    subtitle = self._nested(ent, "subtitle", "text")
                    emp_type = subtitle.lower() if subtitle else None
                    location = self._nested(ent, "metadata", "text")
                    start_date, end_date = (
                        utils.parse_dates(duration) if duration else (None, None)
                    )
                    from_date, _ = (
                        utils.parse_duration(duration) if duration else (None, None)
                    )
                    if from_date and duration and " · " in duration:
                        duration = duration.split(" · ")[1]
                    exps.append(
                        Experience(
                            duration=duration,
                            title=title,
                            company=company,
                            emp_type=emp_type,
                            start_date=start_date,
                            end_date=end_date,
                            location=location,
                        )
                    )
                except Exception as e:  # one malformed role shouldn't drop the rest
                    logger.debug(f"skipping malformed role in multi-exp: {e}")

        # Fallback: no per-role data parsed — use the company-level caption span,
        # which carries the overall tenure across all roles at the company.
        if not exps:
            duration = self._nested(entity, "caption", "text")
            start_date, end_date = (
                utils.parse_dates(duration) if duration else (None, None)
            )
            if company and (start_date or duration):
                exps.append(
                    Experience(
                        duration=duration,
                        company=company,
                        start_date=start_date,
                        end_date=end_date,
                    )
                )

        return exps
