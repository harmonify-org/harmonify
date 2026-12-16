import java.io.File;
import org.eclipse.jgit.api.Git;
import org.eclipse.jgit.api.Status;
import org.eclipse.jgit.lib.Repository;
import org.eclipse.jgit.storage.file.FileRepositoryBuilder;

/** Prints what a JGit-based Gradle plugin (grgit, axion) reads from a folder: the repository it finds walking up,
 *  its branch, HEAD and status. usage: java -cp <jgit+slf4j> JStatus.java <folder> */
public class JStatus {
    public static void main(String[] args) throws Exception {
        FileRepositoryBuilder b = new FileRepositoryBuilder().readEnvironment().findGitDir(new File(args[0]));
        if (b.getGitDir() == null) {
            System.out.println("no repository");
            return;
        }
        try (Repository r = b.build(); Git git = new Git(r)) {
            Status s = git.status().call();
            System.out.println("gitDir=" + r.getDirectory() + " workTree=" + r.getWorkTree());
            System.out.println("branch=" + r.getBranch() + " head=" + r.resolve("HEAD").name());
            System.out.println("clean=" + s.isClean() + " added=" + s.getAdded() + " changed=" + s.getChanged()
                + " modified=" + s.getModified() + " missing=" + s.getMissing() + " removed=" + s.getRemoved()
                + " untracked=" + s.getUntracked() + " conflicting=" + s.getConflicting());
        }
    }
}
