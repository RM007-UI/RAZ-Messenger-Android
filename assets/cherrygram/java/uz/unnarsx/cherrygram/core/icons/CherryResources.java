/**
 * This is the source code of Cherrygram for Android.
 *
 * We do not and cannot prevent the use of our code,
 * but be respectful and credit the original author.
 *
 * Copyright github.com/arsLan4k1390, 2022-2026.
 *
 * Licensed under the GNU GPL v. 3 or later, with the additional terms
 * in ADDITIONAL_TERMS.md at the root of the repository.
 */
package uz.unnarsx.cherrygram.core.icons;

import android.content.res.Resources;
import android.graphics.drawable.Drawable;

import java.util.LinkedHashMap;
import java.util.Map;

import uz.unnarsx.cherrygram.core.icons.icon_replaces.BaseIconReplace;
import uz.unnarsx.cherrygram.core.icons.icon_replaces.SolarIconReplace;

/**
 * Java port of Cherrygram core/icons/CGUIResources.kt.
 * Wraps the activity resources and swaps stock drawables for the Solar icon pack.
 * Cherrygram's debug logger and the icon-pack switcher preference are not part of this port;
 * the pack is the Cherrygram default Solar pack.
 */
@SuppressWarnings("deprecation")
public class CherryResources extends Resources {

    private static final int CACHE_LIMIT = 300;

    private final Resources wrapped;
    private final BaseIconReplace activeReplacement = new SolarIconReplace();

    private final LinkedHashMap<String, Drawable.ConstantState> drawableCache =
            new LinkedHashMap<String, Drawable.ConstantState>(CACHE_LIMIT, 0.75f, true) {
                @Override
                protected boolean removeEldestEntry(Map.Entry<String, Drawable.ConstantState> eldest) {
                    if (size() > CACHE_LIMIT) {
                        drawableCache.clear();
                        return true;
                    }
                    return false;
                }
            };

    public CherryResources(Resources base) {
        super(base.getAssets(), base.getDisplayMetrics(), base.getConfiguration());
        this.wrapped = base;
    }

    private Drawable getCachedDrawable(String cacheKey, int replacementId, int originalId,
                                       boolean forDensity, int density, Theme theme) {
        Drawable.ConstantState state = drawableCache.get(cacheKey);
        if (state == null) {
            Drawable loaded;
            try {
                if (forDensity) {
                    loaded = wrapped.getDrawableForDensity(replacementId, density, theme);
                } else {
                    loaded = wrapped.getDrawable(replacementId, theme);
                }
            } catch (NotFoundException e) {
                if (replacementId == originalId) {
                    throw e;
                }
                // Source resource not in this Telegram revision: keep the stock icon.
                try {
                    loaded = forDensity
                            ? wrapped.getDrawableForDensity(originalId, density, theme)
                            : wrapped.getDrawable(originalId, theme);
                } catch (NotFoundException fallbackError) {
                    return null;
                }
            }
            state = loaded != null ? loaded.getConstantState() : null;
            if (state == null) {
                return null;
            }
            drawableCache.put(cacheKey, state);
        }
        Drawable drawable = state.newDrawable(wrapped, theme);
        return drawable != null ? drawable.mutate() : null;
    }

    @Override
    public Drawable getDrawable(int id) throws NotFoundException {
        int replacementId = activeReplacement.wrap(id);
        return getCachedDrawable(replacementId + ":plain", replacementId, id, false, 0, null);
    }

    @Override
    public Drawable getDrawable(int id, Theme theme) throws NotFoundException {
        int replacementId = activeReplacement.wrap(id);
        return getCachedDrawable(replacementId + ":theme:" + (theme != null ? System.identityHashCode(theme) : 0),
                replacementId, id, false, 0, theme);
    }

    @Override
    public Drawable getDrawableForDensity(int id, int density) throws NotFoundException {
        int replacementId = activeReplacement.wrap(id);
        return getCachedDrawable(replacementId + ":density:" + density, replacementId, id, true, density, null);
    }

    @Override
    public Drawable getDrawableForDensity(int id, int density, Theme theme) {
        int replacementId = activeReplacement.wrap(id);
        return getCachedDrawable(replacementId + ":density:" + density + ":theme:"
                + (theme != null ? System.identityHashCode(theme) : 0), replacementId, id, true, density, theme);
    }
}
