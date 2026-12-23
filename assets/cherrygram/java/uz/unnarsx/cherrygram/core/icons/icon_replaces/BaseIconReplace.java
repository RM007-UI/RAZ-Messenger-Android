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
package uz.unnarsx.cherrygram.core.icons.icon_replaces;

import android.util.SparseIntArray;

/**
 * Java port of Cherrygram core/icons/icon_replaces/BaseIconReplace.kt.
 * Maps a stock Telegram drawable id to a replacement drawable id.
 */
public abstract class BaseIconReplace {

    protected SparseIntArray replaces = new SparseIntArray();

    public int wrap(int id) {
        int index = replaces.indexOfKey(id);
        return index >= 0 ? replaces.valueAt(index) : id;
    }
}
