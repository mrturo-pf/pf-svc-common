# Maintaining shared infrastructure

Checklists for adding, changing, and deprecating shared infrastructure. The rules
that govern these changes are in [`AGENTS.md`](../AGENTS.md).

## Adding New Shared Infrastructure

1. **Evaluate necessity:** Will 3+ repos benefit?
2. **Document well:** Update `README.md` and the specific README
3. **Test with existing services:** Ensure no breakage
4. **Announce:** Notify team of new shared resource

## Modifying Existing Infrastructure

1. **Check impact:** Which services use this?
2. **Backward compatibility:** Avoid breaking changes if possible
3. **Update documentation:** Keep READMEs current
4. **Test thoroughly:** Run checks on all affected services
5. **Communicate:** Announce breaking changes

## Deprecating Infrastructure

1. **Announce deprecation:** Give advance notice
2. **Provide migration path:** Document how to update
3. **Set deadline:** Allow time for migration
4. **Remove cleanly:** Delete files, update docs
